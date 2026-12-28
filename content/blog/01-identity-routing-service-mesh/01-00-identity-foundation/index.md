---
title: "Phần 1: Nền tảng Identity - Tích hợp Keycloak và OAuth2-Proxy vào Istio Mesh"
date: 2024-09-02T10:00:00Z
draft: false
author: Nguyễn Châu Hiếu Duy
tags: ['Security', 'ServiceMesh', 'Keycloak']
series: ["Zero Trust in Practice"]
weight: 1
summary: "Hướng dẫn cài đặt, cấu hình Keycloak cơ bản và kết nối với Istio thông qua OAuth2-Proxy làm nền tảng cho kiến trúc Zero Trust."
image: "cover.light.svg"
---

Bài đầu tiên của series dựng **nền tảng Identity**: một Identity Provider (Keycloak), một "trạm kiểm soát" (OAuth2-Proxy) và một ứng dụng demo chạy trong Istio Ambient Mesh. Hoàn thành phần này, mọi phần còn lại của series - authorization tập trung (Phần 2) và định tuyến theo danh tính (Phần 3) - đều đứng trên cùng một nền móng.

## Yêu cầu

- Một cụm Kubernetes đã cài Gateway API CRDs và Istio ở **ambient mode** (istiod, istio-cni, ztunnel).
- Một Keycloak truy cập được qua HTTPS, trong bài là `https://iam.duynch.lab`.
- DNS trỏ `*.duynch.lab` về IP của gateway, và một TLS Secret `duynch-lab-tls` cho domain đó trong namespace `ingress-internal`.

Domain `duynch.lab`, IP `192.168.10.241` và CA nội bộ `DuyHomelab Root CA` là giá trị của môi trường ví dụ; hãy thay bằng giá trị của bạn. Secret trong bài được thay bằng placeholder dạng `<KEYCLOAK-CLIENT-SECRET>`.

## Kiến trúc tổng quan

Sơ đồ dưới đây là toàn bộ lab mà series sẽ xây dựng. Phần 1 lo phần màu tím: Keycloak phát hành danh tính, OAuth2-Proxy giữ phiên đăng nhập. Hai phần sau lần lượt "bật" các thành phần màu cam và xanh dương.

{{< d2 src="architecture" alt="Kiến trúc lab: trình duyệt đi qua iam-gateway, gateway hỏi oauth2-proxy (kết nối Keycloak), rồi chuyển request qua HBONE tới waypoint của namespace demo-app để định tuyến sang stable hoặc canary" caption="Kiến trúc của cả series. Tím: Identity (Phần 1) · Cam: kiểm soát truy cập ở edge (Phần 2) · Xanh dương: định tuyến trong mesh (Phần 3)." >}}

Điểm cốt lõi của kiến trúc là OAuth2-Proxy chạy ở chế độ *middleware* (auth check): Edge Proxy (Envoy của Istio Gateway) gửi một request "kiểm tra" tới OAuth2-Proxy cho mỗi request của người dùng, và nếu người dùng chưa đăng nhập thì OAuth2-Proxy điều hướng họ tới **Keycloak**. Vì sao dùng chế độ *middleware* thay vì *reverse-proxy* (đứng trước ứng dụng và proxy toàn bộ traffic)?

- OAuth2-Proxy **không phải xử lý toàn bộ traffic** tới ứng dụng - nó chỉ nhận các request "kiểm tra" → tốn ít tài nguyên hơn hẳn, và không trở thành điểm nghẽn của mọi request.
- **Cấu hình tập trung ở một chỗ**: muốn đưa thêm một ứng dụng vào sau lớp đăng nhập, chỉ cần thêm một route và một rule, không phải deploy thêm instance OAuth2-Proxy.

Chế độ reverse-proxy dễ dựng hơn nhiều, nhưng chỉ hợp lý khi có 2-3 ứng dụng cần bảo vệ.

Các thành phần trong lab:

| Thành phần | Namespace / Domain | Vai trò |
|---|---|---|
| Keycloak | `iam.duynch.lab` (realm `demo-app`) | Identity Provider, phát hành JWT |
| OAuth2-Proxy v7.6.0 | namespace `iam-staging` | Trạm kiểm soát đăng nhập (OIDC client) |
| Istio Gateway | `iam-gateway` ở namespace `ingress-internal` | Điểm vào (edge) của cluster |
| Waypoint | `waypoint` ở namespace `demo-app` | Proxy L7 của ambient mesh (dùng ở Phần 3) |
| Demo App | namespace `demo-app` | Ứng dụng demo (nginx) để test luồng SSO |

## Chuẩn bị hạ tầng: Gateway API, namespace và waypoint

Điểm vào cluster được định nghĩa bằng **Gateway API** (thay vì các CRD cũ của Istio như `Gateway`/`VirtualService`). Gateway được cấp một IP cố định từ Cilium LB IPAM qua annotation, terminate TLS ở lớp edge, và chỉ chấp nhận route từ các namespace có label `networking-zone: internal`:

```yaml
apiVersion: gateway.networking.k8s.io/v1
kind: Gateway
metadata:
  name: iam-gateway
  namespace: ingress-internal
  annotations:
    io.cilium/lb-ipam-ips: 192.168.10.241   # IP LoadBalancer do Cilium cấp
spec:
  gatewayClassName: istio
  listeners:
    # Listener HTTP: chỉ làm nhiệm vụ đẩy mọi request sang HTTPS
    - allowedRoutes:
        namespaces:
          from: Selector
          selector:
            matchLabels:
              networking-zone: internal
      name: http2
      port: 80
      protocol: HTTP
    # Listener HTTPS: terminate TLS với cert nội bộ
    - allowedRoutes:
        namespaces:
          from: Selector
          selector:
            matchLabels:
              networking-zone: internal
      name: https
      port: 443
      protocol: HTTPS
      tls:
        certificateRefs:
          - group: ""
            kind: Secret
            name: duynch-lab-tls
        mode: Terminate
---
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: iam-http2https
  namespace: ingress-internal
spec:
  parentRefs:
    - group: gateway.networking.k8s.io
      kind: Gateway
      name: iam-gateway
      sectionName: http2
  rules:
    - filters:
        - requestRedirect:
            scheme: https
            statusCode: 301
          type: RequestRedirect
      matches:
        - path:
            type: PathPrefix
            value: /
```

Với `gatewayClassName: istio`, Istio tự tạo Deployment và Service cho gateway với tên `<tên-gateway>-istio`, tức là `iam-gateway-istio` trong namespace `ingress-internal`. Cái tên này sẽ xuất hiện lại khi debug ở Phần 2 và trong SPIFFE identity ở Phần 3.

Tiếp theo là namespace của ứng dụng demo. Ba label dưới đây đều có ý nghĩa với ambient mesh:

```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: demo-app
  labels:
    istio.io/dataplane-mode: ambient   # workload trong ns này dùng ztunnel, không cần sidecar
    istio.io/use-waypoint: waypoint    # traffic L7 phải đi qua waypoint tên "waypoint"
    networking-zone: internal          # cho phép ns này gắn route vào iam-gateway
```

- `istio.io/dataplane-mode: ambient`: các pod trong namespace dùng dataplane ambient - traffic được ztunnel trên mỗi node mã hóa mTLS, không cần sidecar.
- `istio.io/use-waypoint: waypoint`: khai báo waypoint tên `waypoint` là nơi xử lý L7 cho các service của namespace.
- `networking-zone: internal`: label mà `allowedRoutes` của `iam-gateway` dựa vào để cho phép namespace này đính kèm HTTPRoute.

Vì namespace đã trỏ tới waypoint tên `waypoint`, hãy tạo luôn waypoint ở bước này. Lúc này waypoint chưa mang policy L7 nào nên traffic đi qua nó không thay đổi gì; vai trò thật sự của nó sẽ được giải thích ở Phần 3. Tạo sớm giúp lab luôn ở trạng thái nhất quán khi bạn đi tuần tự từng phần:

```yaml
apiVersion: gateway.networking.k8s.io/v1
kind: Gateway
metadata:
  name: waypoint
  namespace: demo-app
spec:
  gatewayClassName: istio-waypoint
  listeners:
    - name: mesh
      port: 15008
      protocol: HBONE
```

## Cấu hình Keycloak

Nếu bạn chưa quen Keycloak/OIDC, hãy hiểu `client` là một "user" nhưng dành cho ***ứng dụng***. Thông qua client này, ứng dụng có thể trao đổi authorization code lấy token, và từ đó biết được người dùng đã đăng nhập thành công hay chưa.

Trong Admin Console của Keycloak (`https://iam.duynch.lab`), thực hiện các bước sau:

1. **Tạo Realm** `demo-app` - tách biệt với các realm khác trên cùng Keycloak.
2. **Tạo Client** `istio-oauth2-proxy` với cấu hình:
   - `Client authentication: On` (client confidential - có client secret).
   - `Standard flow: On` (Authorization Code Flow).
   - `Valid redirect URIs`: `https://demo-app.duynch.lab/oauth2/callback` - đúng đường dẫn mà OAuth2-Proxy sẽ lắng nghe.
   - `Web origins`: `https://demo-app.duynch.lab`.
   - `PKCE Method: S256` - Keycloak từ chối mọi authorization request không kèm `code_challenge`, khớp với `code_challenge_method` của OAuth2-Proxy ở phần sau.
   - `Direct access grants: Off` - client này chỉ cần Authorization Code Flow; Phần 3 sẽ bật tạm grant này để test rồi tắt lại.

   {{< screenshot src="screenshots/keycloak-client-settings.webp" alt="Tab Settings của client istio-oauth2-proxy: Valid redirect URIs là https://demo-app.duynch.lab/oauth2/callback, Web origins là https://demo-app.duynch.lab, Client authentication bật, chỉ chọn Standard flow, PKCE Method S256" caption="Client `istio-oauth2-proxy` (Keycloak 26.5): Access settings và Capability config." >}}

3. **Khai báo attribute `early_access` trong User Profile** (Realm settings → User profile → Create attribute). Từ Keycloak 24, User Profile luôn bật và *unmanaged attributes* mặc định bị tắt: attribute nào chưa được khai báo thì không gán được cho user, và mapper ở bước sau cũng không có gì để đọc. Hai thiết lập cần có:
   - **Who can edit: chỉ Admin.** Attribute này quyết định ai vào bản canary. Nếu tick cả User, Alice hay Bob đều tự sửa được nó trong Account Console và tự đưa mình vào canary - toàn bộ phần "client không thể tự gắn header" ở Phần 3 trở nên vô nghĩa.
   - **Validator `options`** với hai giá trị `true`/`false`, để admin không gõ nhầm thành `yes` hay `1`: mapper kiểu boolean sẽ đọc những giá trị đó thành `false`.

   {{< screenshot src="screenshots/keycloak-user-profile-early-access.webp" alt="Trang Edit attribute của early_access: Display name Early access, không multivalued, Who can edit và Who can view chỉ tick Admin, validator options với giá trị true và false" caption="Attribute `early_access` trong User Profile: chỉ admin xem và sửa được, giá trị giới hạn ở `true`/`false`." >}}

4. **Tạo protocol mapper** cho claim `early_access`: Clients → `istio-oauth2-proxy` → Client scopes → `istio-oauth2-proxy-dedicated` → Add mapper → By configuration → **User Attribute**:
   - User Attribute: `early_access`, Token Claim Name: `early_access`, Claim JSON Type: `boolean`.
   - **Add to ID token: On** - bắt buộc, vì thứ mà OAuth2-Proxy chuyển xuống phía sau là *ID token* (giải thích ở phần cấu hình OAuth2-Proxy).

   {{< screenshot src="screenshots/keycloak-mapper-early-access.webp" alt="Mapper details của mapper User Attribute early_access: User Attribute early_access, Token Claim Name early_access, Claim JSON Type boolean, Add to ID token và Add to access token bật" caption="Mapper `early_access` trong dedicated scope của client." >}}

   Claim này chưa dùng trong Phần 1, nhưng là nguyên liệu cho bài định tuyến theo JWT Claims ở Phần 3, nên hãy tạo mapper ngay sau khi tạo client.
5. **Tạo user** test: `alice` với attribute `early_access=true`, `bob` không có attribute này, và đặt password cho cả hai (tab Credentials, tắt `Temporary`). Điền luôn email, first name, last name và bật **Email verified**: User Profile mặc định bắt buộc ba trường này, thiếu thì Keycloak chặn lần đăng nhập đầu bằng form "Update profile"; còn OAuth2-Proxy mặc định từ chối ID token có `email_verified: false`.

   {{< screenshot src="screenshots/keycloak-user-alice.webp" alt="Tab Details của user alice: email alice@duynch.lab, first name Alice, last name Tester, trường Early access có giá trị true" caption="Vì attribute đã được khai báo, `Early access` hiện thành một trường riêng trong form của user." >}}

Trước khi rời Keycloak, kiểm tra thành quả mà không cần đăng nhập thử: Clients → `istio-oauth2-proxy` → Client scopes → **Evaluate**, chọn user `alice`, thêm scope `profile` (OAuth2-Proxy mặc định xin `openid email profile`), rồi mở **Generated ID token**. Claim `"early_access": true` phải nằm trong đó, ở dạng boolean chứ không phải chuỗi `"true"`. Chọn `bob` thì claim này không xuất hiện.

{{< screenshot src="screenshots/keycloak-evaluate-id-token.webp" alt="Tab Evaluate của client istio-oauth2-proxy với scope openid và profile, user alice: Generated ID token có aud istio-oauth2-proxy, typ ID và early_access true" caption="ID token mẫu của Alice do Keycloak sinh ra: `aud` là client ID, `typ` là `ID`, và có `early_access: true`." >}}

Nếu Keycloak dùng certificate do CA nội bộ cấp (trong ví dụ là `DuyHomelab Root CA`), OAuth2-Proxy sẽ **không thể** xác thực TLS khi gọi issuer URL cho tới khi CA đó được đưa vào container. Phần triển khai OAuth2-Proxy ngay sau đây xử lý việc này.

## Triển khai OAuth2-Proxy

OAuth2-Proxy chạy ở namespace `iam-staging`. Trước hết, tạo Secret chứa client secret (tab **Credentials** của client `istio-oauth2-proxy`) và cookie secret:

```bash
$ kubectl -n iam-staging create secret generic oauth2-proxy-secrets \
    --from-literal=OAUTH2_PROXY_CLIENT_SECRET='<KEYCLOAK-CLIENT-SECRET>' \
    --from-literal=OAUTH2_PROXY_COOKIE_SECRET="$(openssl rand -base64 32 | tr -- '+/' '-_')"
```

OAuth2-Proxy đọc mọi option từ biến môi trường có tiền tố `OAUTH2_PROXY_`, nên hai giá trị này không cần nằm trong file cấu hình hay trong Git. Cookie secret phải là 16, 24 hoặc 32 byte; lệnh `openssl` ở trên là cách tài liệu của OAuth2-Proxy khuyến nghị để sinh nó. Trong môi trường thật, nên quản lý Secret này bằng External Secrets hoặc Vault thay vì tạo tay.

Phần còn lại của cấu hình nằm trong một ConfigMap:

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: oauth2-proxy-config
  namespace: iam-staging
data:
  oauth2-proxy.cfg: |
    provider = "oidc"
    provider_ca_files = "/etc/pki/tls/cacert.pem"     # CA nội bộ của Keycloak
    skip_provider_button = "true"
    client_id = "istio-oauth2-proxy"
    code_challenge_method = "S256"                    # PKCE
    oidc_issuer_url = "https://iam.duynch.lab/realms/demo-app"
    http_address = "0.0.0.0:4180"
    reverse_proxy = "true"
    upstreams = [ "static://200" ]
    email_domains = [ "*" ]
    cookie_secure = "false"                           # lab - production nên để true
    cookie_refresh = "4m"
    cookie_domains = [ ".duynch.lab" ]
    whitelist_domains = [ ".duynch.lab" ]
    set_authorization_header = "true"
  error.html: |
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="utf-8">
        <title>Redirecting...</title>
        <script>
            window.location.replace("/");
        </script>
    </head>
    <body>
    </body>
    </html>
  cacert.pem: |
    # ... nội dung certificate của DuyHomelab Root CA ...
```

Vài dòng cấu hình đáng chú ý:

- `reverse_proxy = "true"` + `upstreams = [ "static://200" ]`: đây là cặp cấu hình định hình cả chế độ hoạt động. OAuth2-Proxy **không proxy tới backend nào cả** - mọi request có session hợp lệ sẽ được trả về `200 OK` ngay lập tức. Nhờ đó nó trở thành một "auth service" thuần túy, và Envoy (gateway) sẽ dựa vào response này để quyết định cho qua hay từ chối. `reverse_proxy` còn khiến OAuth2-Proxy tin các header `X-Forwarded-*` do gateway gửi tới - cần thiết để nó dựng đúng URL redirect.
- `oidc_issuer_url`: OAuth2-Proxy tự đi khám phá metadata OIDC (`.well-known/openid-configuration`) từ issuer, lấy authorization endpoint, token endpoint và JWKS.
- `code_challenge_method = "S256"`: bật PKCE cho Authorization Code Flow, chống việc authorization code bị đánh cắp và dùng lại.
- `provider_ca_files` + file `cacert.pem`: giải pháp cho bài toán CA nội bộ ở trên. Certificate của Root CA được mount vào container tại `/etc/pki/tls/cacert.pem` để TLS handshake với Keycloak thành công.
- `cookie_domains = [ ".duynch.lab" ]`: cookie `_oauth2_proxy` đặt trên domain gốc, nhờ đó **mọi subdomain** của `.duynch.lab` đều chia sẻ chung một phiên đăng nhập - đây là cốt lõi của trải nghiệm SSO giữa các internal tools. `whitelist_domains` thì cho phép redirect về bất kỳ subdomain nào sau khi đăng nhập.
- `cookie_refresh = "4m"`: mỗi khi session cũ hơn 4 phút, OAuth2-Proxy dùng refresh token để lấy bộ token mới từ Keycloak. Token mặc định của Keycloak chỉ sống 5 phút, nên con số 4 phút đảm bảo token mà OAuth2-Proxy chuyển đi luôn còn hạn.
- `set_authorization_header = "true"`: khi session hợp lệ, OAuth2-Proxy đặt header **`Authorization: Bearer <ID token>`** vào *response* của request kiểm tra. Lưu ý: đây là **ID token**, không phải access token. Header này nằm trên response nên tự nó không đi đâu cả - ở bước đăng ký ExtensionProvider bên dưới, ta sẽ bảo Envoy chép nó vào request gửi tới ứng dụng. Chi tiết tưởng vô dụng này lại là chìa khóa của Phần 3: Istio sẽ đọc chính JWT này để định tuyến theo claim.
- `error.html`: template tùy chỉnh. Khi oauth2-proxy gặp lỗi (ví dụ user bấm "Sign in" khi đã đăng nhập), thay vì để user nhìn trang lỗi trống trơn, template này dùng JS đưa họ về trang chủ.

Deployment và Service:

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: oauth2-proxy
  namespace: iam-staging
  labels:
    app: oauth2-proxy
spec:
  replicas: 1
  selector:
    matchLabels:
      app: oauth2-proxy
  template:
    metadata:
      labels:
        app: oauth2-proxy
    spec:
      containers:
        - name: oauth2-proxy
          image: quay.io/oauth2-proxy/oauth2-proxy:v7.6.0
          args:
            - --config=/etc/oauth2_proxy/oauth2-proxy.cfg
            - --reverse-proxy=true
            - --custom-templates-dir=/etc/oauth2_proxy/templates
          envFrom:
            - secretRef:
                name: oauth2-proxy-secrets   # OAUTH2_PROXY_CLIENT_SECRET, OAUTH2_PROXY_COOKIE_SECRET
          ports:
            - containerPort: 4180
              name: http
          volumeMounts:
            - name: config
              mountPath: /etc/oauth2_proxy/oauth2-proxy.cfg
              subPath: oauth2-proxy.cfg
            - name: config
              mountPath: /etc/pki/tls/cacert.pem
              subPath: cacert.pem
            - name: config
              mountPath: /etc/oauth2_proxy/templates/error.html
              subPath: error.html
              readOnly: true
      volumes:
        - name: config
          configMap:
            name: oauth2-proxy-config
---
apiVersion: v1
kind: Service
metadata:
  name: oauth2-proxy
  namespace: iam-staging
spec:
  selector:
    app: oauth2-proxy
  ports:
    - name: http-oauth2
      port: 4180
      targetPort: 4180
```

## Định tuyến: đường /oauth2 và ứng dụng demo

Trước khi bật bất kỳ thứ gì ở tầng mesh, cần hai route: một để đưa luồng OAuth2 (login/callback/logout) tới OAuth2-Proxy, một để dẫn traffic chính tới ứng dụng demo:

```yaml
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: auth-route
  namespace: iam-staging
spec:
  parentRefs:
    - name: iam-gateway
      namespace: ingress-internal
  hostnames:
    - "demo-app.duynch.lab"
  rules:
    - matches:
        - path:
            type: PathPrefix
            value: /oauth2
      backendRefs:
        - name: oauth2-proxy
          port: 4180
---
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: demo-app-route
  namespace: demo-app
spec:
  parentRefs:
    - name: iam-gateway
      namespace: ingress-internal
  hostnames:
    - "demo-app.duynch.lab"
  rules:
    - backendRefs:
        - name: demo-app-stable
          port: 80
```

> `auth-route` nằm ở namespace `iam-staging`, nên namespace này cũng phải mang label `networking-zone: internal` thì mới được gắn vào `iam-gateway`.

Cùng lúc đó, ứng dụng demo chỉ là nginx phục vụ một trang tĩnh, được nạp từ ConfigMap:

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: app-content
  namespace: demo-app
data:
  stable.html: "<h1>Welcome to Demo App - STABLE</h1>"
  canary.html: "<h1>Welcome to Demo App - CANARY</h1>"  # dành cho Phần 3
---
apiVersion: v1
kind: Service
metadata:
  name: demo-app-stable
  namespace: demo-app
  labels:
    # Ép traffic từ ingress gateway đi qua waypoint (giải thích kỹ ở Phần 3)
    istio.io/ingress-use-waypoint: "true"
spec:
  selector:
    app: demo-app-stable
  ports:
    - port: 80
      targetPort: 80
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: demo-app-stable
  namespace: demo-app
spec:
  replicas: 1
  selector:
    matchLabels:
      app: demo-app-stable
  template:
    metadata:
      labels:
        app: demo-app-stable
    spec:
      containers:
        - name: nginx
          image: nginx:alpine
          ports:
            - containerPort: 80
          volumeMounts:
            - name: html
              mountPath: /usr/share/nginx/html/index.html
              subPath: stable.html
      volumes:
        - name: html
          configMap:
            name: app-content
```

## Đăng ký OAuth2-Proxy vào Istio Mesh: ExtensionProvider

Bước cuối cùng nối OAuth2-Proxy với Istio: khai báo OAuth2-Proxy như một **extension provider** trong mesh config. Lúc này Istio mới "biết" sự tồn tại của một external authorization service; việc *ép* traffic phải đi qua nó sẽ là nội dung của Phần 2:

```yaml
apiVersion: install.istio.io/v1alpha1
kind: IstioOperator
spec:
  meshConfig:
    extensionProviders:
      - name: oauth2-proxy
        envoyExtAuthzHttp:
          # FQDN của Service OAuth2-Proxy - PHẢI khớp service/namespace thật
          service: oauth2-proxy.iam-staging.svc.cluster.local
          port: 4180
          includeRequestHeadersInCheck:
            - authorization
            - cookie
            - x-forwarded-host
            - x-forwarded-proto
            - x-forwarded-uri
          headersToUpstreamOnAllow:
            - authorization
            - cookie
            - path
            - x-auth-request-user
            - x-auth-request-email
            - x-auth-request-groups
            - x-auth-request-tier
            - x-auth-request-tenant
          headersToDownstreamOnDeny:
            - content-type
            - location
            - set-cookie
```

Manifest trên dành cho Istio cài bằng `istioctl` (`IstioOperator`). Nếu cài bằng Helm, đặt nguyên block `meshConfig` vào values của chart `istiod`.

Giải thích nhanh ba nhóm header:

- `includeRequestHeadersInCheck`: những header của client mà Envoy gửi kèm trong request kiểm tra. `cookie` là bắt buộc - đây là cách Envoy đưa session của user tới OAuth2-Proxy; còn các header `x-forwarded-*` giúp OAuth2-Proxy dựng đúng URL redirect (scheme, host) khi phải đưa user về trang đăng nhập.
- `headersToUpstreamOnAllow`: khi được phép đi tiếp, những header này được chép từ response của OAuth2-Proxy sang request gửi tới ứng dụng. `authorization` chính là nơi ID token đi qua - nền tảng cho Phần 3. Các header `x-auth-request-*` (user, email, groups...) chỉ xuất hiện nếu bạn bật thêm `set_xauthrequest = "true"` cho OAuth2-Proxy; cấu hình trong bài chưa bật, Phần 2 sẽ nói rõ hơn.
- `headersToDownstreamOnDeny`: khi bị từ chối, đây là những header được trả về trình duyệt. Thiếu `location` và `set-cookie` thì luồng redirect đăng nhập sẽ không bao giờ hoạt động - trình duyệt chỉ nhận được một trang lỗi.

> **Lưu ý:** `service` phải là FQDN của Service thật, dạng `<service>.<namespace>.svc.cluster.local`. Nếu sai namespace, gateway từ chối mọi request và log của Envoy chỉ báo `ext_authz` không kết nối được. Khi gặp triệu chứng này, đối chiếu FQDN trong mesh config với kết quả `kubectl get svc -A | grep oauth2-proxy` trước tiên.

## Luồng đăng nhập OIDC diễn ra thế nào

Trước khi kiểm chứng, hãy xem chuyện gì xảy ra khi một người dùng đăng nhập lần đầu. Ở thời điểm này chưa có policy nào trong mesh: gateway chỉ đơn giản chuyển mọi đường dẫn `/oauth2/*` tới OAuth2-Proxy nhờ `auth-route`.

{{< d2 src="oidc-login" alt="Sequence diagram: trình duyệt gọi /oauth2/start, bị chuyển sang Keycloak đăng nhập, quay về /oauth2/callback; oauth2-proxy đổi code kèm PKCE verifier lấy token rồi đặt cookie _oauth2_proxy" caption="Authorization Code Flow + PKCE qua OAuth2-Proxy. Cookie session được đặt trên `.duynch.lab` nên dùng chung cho mọi subdomain." >}}

Vài điểm đáng để ý trong luồng này:

- **Bước 3**: OAuth2-Proxy sinh `code_verifier` ngẫu nhiên, gửi đi `code_challenge` (băm SHA-256 của verifier) cùng `state`, và ghi các giá trị cần đối chiếu vào cookie `_oauth2_proxy_csrf`.
- **Bước 8**: authorization code chỉ đổi được lấy token khi kèm đúng `code_verifier` *và* `client_secret` - kẻ nghe lén được code ở bước 5 cũng không dùng được.
- **Bước 10**: mặc định OAuth2-Proxy lưu session ngay trong cookie: bộ token (ID, access, refresh) được mã hóa bằng `cookie_secret` rồi đặt vào cookie `_oauth2_proxy`. Vì token của Keycloak khá dài, cookie có thể vượt 4KB và bị tách thành `_oauth2_proxy_0`, `_oauth2_proxy_1`... - nhớ điều này khi copy cookie để test bằng `curl`.

## Kiểm chứng luồng đăng nhập

Máy dùng để test cần tin CA nội bộ đã ký certificate của `*.duynch.lab` (hoặc thêm `--cacert` vào các lệnh `curl` dưới đây). Kiểm tra bằng `curl`, chưa có cookie nào:

```bash
$ curl -sI https://demo-app.duynch.lab/oauth2/start | head -2
HTTP/2 302
location: https://iam.duynch.lab/realms/demo-app/protocol/openid-connect/auth?client_id=istio-oauth2-proxy&code_challenge=...&code_challenge_method=S256&...
```

OAuth2-Proxy (qua `auth-route`) điều hướng trình duyệt sang Keycloak, kèm `code_challenge` của PKCE - đúng như thiết kế. Sau khi đăng nhập bằng user `alice` và quay lại ứng dụng, trong browser devtools sẽ thấy cookie `_oauth2_proxy` trên domain `.duynch.lab`. Copy **toàn bộ** giá trị header `Cookie` (tab Network → request bất kỳ tới `demo-app.duynch.lab`) vào một biến, rồi kiểm tra trạng thái đăng nhập bằng endpoint `/oauth2/auth`:

```bash
$ COOKIE='_oauth2_proxy=...'   # dán nguyên header Cookie từ devtools

# Có cookie (đã đăng nhập)
$ curl -s -o /dev/null -w "%{http_code}\n" -H "Cookie: $COOKIE" \
    https://demo-app.duynch.lab/oauth2/auth
202

# Không có cookie
$ curl -s -o /dev/null -w "%{http_code}\n" https://demo-app.duynch.lab/oauth2/auth
401
```

`202` là tín hiệu OAuth2-Proxy xác nhận session hợp lệ, `401` là chưa đăng nhập. Ở Phần 2, Envoy cũng sẽ hỏi OAuth2-Proxy cho *mọi* request, nhưng gửi kèm đường dẫn gốc (ví dụ `/`) thay vì `/oauth2/auth`. Với session hợp lệ, OAuth2-Proxy trả `200` từ upstream `static://200` - và với Envoy, chỉ `200` mới được tính là "cho qua".

Đến đây nền tảng Identity đã sẵn sàng: Keycloak phát hành danh tính (kèm claim `early_access` trong ID token), OAuth2-Proxy giữ phiên đăng nhập chung cho cả `.duynch.lab`, và Istio đã biết đến một external authorization provider. Phần tiếp theo, ta sẽ *ép* mọi request tới các internal tools phải qua trạm kiểm soát này.

---
References:
- https://oauth2-proxy.github.io/oauth2-proxy/configuration/overview
- https://istio.io/latest/docs/reference/config/security/authorization-policy/
- https://istio.io/latest/docs/tasks/security/authorization/authz-custom/
- https://www.keycloak.org/docs/latest/server_admin/#user-profile
- https://www.keycloak.org/documentation
