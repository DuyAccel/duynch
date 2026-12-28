---
title: "Phần 3: Smart Routing - Advanced Routing trong Istio dựa trên JWT Claims"
date: 2024-09-04T10:00:00Z
draft: false
author: Nguyễn Châu Hiếu Duy
tags: ['Security', 'ServiceMesh', 'Keycloak']
series: ["Zero Trust in Practice"]
weight: 3
summary: "Định tuyến theo danh tính người dùng (JWT claims) để làm A/B testing, canary release với Istio Ambient: waypoint, RequestAuthentication và HTTPRoute - không sửa một dòng code ứng dụng."
image: "cover.light.svg"
---

Hai phần trước đã trả lời câu hỏi "*người này được phép truy cập không?*". Phần cuối của series sẽ trả lời câu hỏi thú vị hơn: "*người này nên được đưa tới phiên bản nào của ứng dụng?*".

Một cách làm canary phổ biến: dựng pod `canary`, rồi viết một rule ở ingress "nếu header `X-Canary` bằng `true` thì route sang bản mới". Cách này chạy tốt khi test, nhưng là một lỗ hổng: bất kỳ ai có `curl` hoặc browser devtools đều tự gắn được header đó. Thứ ta thật sự cần là **định tuyến theo danh tính** - Identity Provider quyết định ai được dùng tính năng mới, dựa trên hồ sơ của người dùng, nhóm của họ, hay việc họ có phải beta tester hay không.

Kịch bản của bài: Alice là QA nội bộ, được đánh dấu `early_access=true` trong Keycloak. Cô ấy phải tự động vào bản `canary` mà không cần làm gì đặc biệt. Bob, cũng như mọi người khác, ở lại bản `stable`. Không sửa một dòng code nào trong ứng dụng.

## Luồng danh tính end-to-end

Trước khi vào cấu hình, hãy nắm chuỗi chuyển giao danh tính - thiếu một mắt xích nào thì routing sẽ không chạy:

{{< d2 src="e2e-request" alt="Sequence diagram: trình duyệt gửi request kèm cookie, iam-gateway qua ext_authz gắn ID token rồi chuyển qua HBONE tới waypoint; waypoint xác minh JWT, chép claim ra header, kiểm tra ALLOW rồi định tuyến tới pod canary hoặc stable" caption="Một request của Alice từ trình duyệt tới pod. Bước 6a/6b là hai nhánh của HTTPRoute trên waypoint." >}}

1. **Chặn ở edge**: Alice mở `demo-app.duynch.lab`. Policy `CUSTOM` trên `iam-gateway` (Phần 2) hỏi OAuth2-Proxy: "*cô ấy đã đăng nhập chưa?*". Nếu chưa, luồng đăng nhập OIDC của Phần 1 diễn ra.
2. **Trao token**: session hợp lệ, OAuth2-Proxy trả `200` kèm `Authorization: Bearer <ID token>`. Gateway chép header này vào request (nhờ `headersToUpstreamOnAllow`). ID token của Alice chứa `"early_access": true`.
3. **Đường hầm ambient**: Service `demo-app-stable` mang label `istio.io/ingress-use-waypoint: "true"`, nên gateway không gửi thẳng tới pod mà bọc request trong một tunnel **HBONE** (HTTP CONNECT trên mTLS, cổng `15008`) và gửi tới **waypoint**.
4. **Trích xuất claim**: trong waypoint, `RequestAuthentication` xác minh chữ ký JWT với JWKS của Keycloak, rồi chép claim `early_access` ra header `x-jwt-claims-early-access: true`.
5. **Kiểm tra danh tính**: `AuthorizationPolicy` (ALLOW) chỉ cho qua request có JWT hợp lệ của realm `demo-app`.
6. **Định tuyến**: `HTTPRoute` thấy header bằng `"true"` → gửi request sang `demo-app-canary`; mọi người khác về `demo-app-stable`. Ở chặng cuối, ztunnel chỉ nhận kết nối mang danh tính của waypoint.

Mắt xích đầu tiên đã có sẵn từ Phần 1: OAuth2-Proxy chạy với `set_authorization_header = "true"`, và ở Phần 2 ta đã tận mắt thấy ID token tới được ứng dụng. Việc còn lại là cho Istio đọc và dùng nó.

## Bước 1: Claim early_access trong ID token

Istio không thể định tuyến theo thứ mà nó không nhìn thấy, nên JWT phải mang claim cần thiết. Phần 1 đã chuẩn bị sẵn: attribute `early_access` khai báo trong User Profile của realm, một mapper **User Attribute** gắn vào client `istio-oauth2-proxy` với **Add to ID token: On**, Alice có attribute còn Bob thì không. Sơ đồ dưới đây là toàn bộ "hành trình" của claim đó:

{{< d2 src="claim-lineage" alt="Attribute early_access của alice được mapper đưa vào ID token, OAuth2-Proxy giữ token trong session và gateway gửi nó dưới dạng Bearer token; waypoint xác minh, chép claim ra header và HTTPRoute đưa request tới demo-app-canary" caption="Từ một attribute của user tới quyết định định tuyến: mỗi chặng đều nằm trong tay hạ tầng, client không chạm được vào." >}}

> **Lưu ý: claim phải nằm trong ID token.** Nhiều hướng dẫn đưa claim vào *access token*, nhưng `set_authorization_header` của OAuth2-Proxy đặt **ID token** vào header `Authorization`. Nếu mapper chỉ bật "Add to access token", Istio vẫn xác minh JWT thành công - chỉ là không bao giờ thấy claim, và mọi người đều về `stable`. Kiểm tra nhanh bằng hàm `jwt_payload` ở Phần 2. Cũng đừng thêm `pass_access_token` hay `pass_authorization_header` với hy vọng "cho chắc": ở chế độ auth check, chúng chỉ tác động lên request mà OAuth2-Proxy gửi tới upstream của chính nó (`static://200`), không phải thứ Envoy forward đi - bỏ chúng đi cho cấu hình khỏi gây nhầm lẫn.

Nếu muốn cả một nhóm beta tester cùng vào canary, đặt attribute `early_access` ở cấp **group** thay vì sửa từng user: mapper User Attribute đọc cả attribute mà user thừa hưởng từ group của mình.

## Bước 2: Waypoint và đường đi của traffic từ ingress

Trong ambient mode, sidecar không còn nữa. Ztunnel trên mỗi node chỉ lo L4 (mTLS, danh tính, policy L4); mọi xử lý L7 (xác minh JWT, thao tác header, routing) diễn ra ở **waypoint proxy** - một Gateway API Gateway với `gatewayClassName: istio-waypoint`. Waypoint này đã được tạo ở Phần 1:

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

Namespace `demo-app` mang label `istio.io/use-waypoint: waypoint`, nên mọi traffic **từ trong mesh** tới các service của namespace này sẽ đi qua waypoint.

Còn một đường đi nữa cần xử lý: traffic từ **ingress gateway**. Mặc định, request đi vào từ gateway *không* đi qua waypoint của service đích - gateway đã là một proxy L7, nên Istio để nó gửi thẳng tới pod. Đó là lý do Service `demo-app-stable` mang label:

```yaml
labels:
  istio.io/ingress-use-waypoint: "true"
```

{{< d2 src="ingress-waypoint" alt="So sánh hai trường hợp: không có label thì gateway tunnel thẳng tới pod, bỏ qua waypoint và bị ztunnel reset; có label thì gateway gửi tới waypoint, waypoint áp JWT và routing rồi ztunnel cho phép tới pod" caption="Cùng một request từ trình duyệt, có và không có `istio.io/ingress-use-waypoint`." >}}

Label này đang ở trạng thái Beta; trên Service nó có từ các bản Istio 1.2x, và từ 1.25 có thể đặt cả ở cấp namespace. Hãy kiểm tra tài liệu của đúng phiên bản bạn đang chạy.

> **Lưu ý: label `istio.io/ingress-use-waypoint` là bắt buộc.** Ambient mesh vận hành theo ý định tường minh: thiếu label này, gateway bỏ qua waypoint và tunnel thẳng tới pod. Nếu bạn đã có policy chặn đường vòng ở Bước 4, ztunnel sẽ cắt kết nối và trình duyệt nhận `503`. Nếu chưa, hậu quả còn khó thấy hơn: RequestAuthentication và HTTPRoute bị bỏ qua trong im lặng - trình duyệt luôn thấy `STABLE`, trong khi `curl` từ một pod trong mesh lại được route đúng.

## Bước 3: RequestAuthentication - xác minh và "trích xuất" claim

```yaml
apiVersion: security.istio.io/v1
kind: RequestAuthentication
metadata:
  name: demo-app-jwt
  namespace: demo-app
spec:
  targetRefs:
    - kind: Service
      group: ""
      name: demo-app-stable
    - kind: Service
      group: ""
      name: demo-app-canary
  jwtRules:
    - issuer: https://iam.duynch.lab/realms/demo-app
      jwksUri: https://iam.duynch.lab/realms/demo-app/protocol/openid-connect/certs
      outputClaimToHeaders:
        - header: x-jwt-claims-early-access
          claim: early_access
```

Với mọi request tới hai service trên, waypoint làm ba việc:

1. **Xác minh JWT** trong header `Authorization` - kiểm tra issuer, hạn dùng và chữ ký qua JWKS của Keycloak. Token hỏng, hết hạn, hoặc sai issuer → `401` ngay từ tầng authentication.
2. **Trích xuất claim**: giá trị của claim `early_access` (kiểu boolean) được ghi vào header `x-jwt-claims-early-access` dưới dạng chuỗi `"true"`. Nếu request đã có sẵn header cùng tên, nó bị ghi đè.
3. **Gắn danh tính** cho request (*request principal* có dạng `<issuer>/<sub>`) để AuthorizationPolicy ở Bước 4 dùng.

Hai chi tiết dễ bỏ sót:

- `targetRefs` trỏ vào **Service**, không phải workload - policy bám theo service, dù đằng sau scale lên bao nhiêu pod. Policy gắn vào cả `demo-app-canary`: nếu chỉ gắn vào `demo-app-stable`, một pod trong mesh gọi thẳng `demo-app-canary` sẽ không bị kiểm tra JWT.
- **RequestAuthentication không chặn request không có token.** Nó chỉ từ chối token *sai*; request không mang token vẫn đi tiếp, chỉ là không có danh tính. Việc bắt buộc phải có danh tính thuộc về Bước 4.

Còn một điều nữa liên quan tới CA nội bộ ở Phần 1: mặc định **istiod** (chứ không phải waypoint) là bên tải JWKS từ `jwksUri` rồi đẩy xuống proxy. Với Keycloak dùng CA nội bộ, istiod cũng phải tin CA đó; nếu không, nó không tải được public key, và *mọi* token đều bị từ chối với `401`. Khi gặp triệu chứng này, xem log của istiod trước tiên. Cách khác là nhúng thẳng JWKS vào trường `jwks` của `jwtRules`, đổi lại phải tự cập nhật khi Keycloak xoay khóa.

## Bước 4: AuthorizationPolicy - bắt buộc phải có danh tính

```yaml
apiVersion: security.istio.io/v1
kind: AuthorizationPolicy
metadata:
  name: demo-app-require-jwt
  namespace: demo-app
spec:
  targetRefs:
    - kind: Service
      group: ""
      name: demo-app-stable
    - kind: Service
      group: ""
      name: demo-app-canary
  action: ALLOW
  rules:
    - from:
        - source:
            requestPrincipals:
              - "https://iam.duynch.lab/realms/demo-app/*"
```

`requestPrincipals` chỉ match với request mang JWT hợp lệ của issuer tương ứng. Khi một service đã có policy `ALLOW`, mọi request không match rule nào đều bị từ chối - tức là hiệu ứng "mặc định từ chối": không có JWT hợp lệ của realm `demo-app` thì không có đường nào vào service. Ghép Bước 3 và Bước 4 lại, đây là toàn bộ các quyết định mà waypoint đưa ra cho một request:

{{< d2 src="waypoint-decisions" alt="Lưu đồ trong waypoint: không có token thì đi tiếp nhưng bị policy ALLOW trả 403; token không hợp lệ thì 401; token hợp lệ thì claim được chép ra header, qua ALLOW và được route sang canary nếu header bằng true, còn lại sang stable" caption="Thứ tự xử lý trong waypoint: RequestAuthentication (jwt_authn) → AuthorizationPolicy (rbac) → HTTPRoute (router)." >}}

Lớp phòng thủ cuối cùng - chặn đường đi tắt:

```yaml
apiVersion: security.istio.io/v1
kind: AuthorizationPolicy
metadata:
  name: demo-app-bypass-prevention
  namespace: demo-app
spec:
  action: DENY
  rules:
    - from:
        - source:
            notPrincipals:
              - "cluster.local/ns/demo-app/sa/waypoint"
```

Policy này khác hai policy trên ở *nơi thực thi*. Nó không có `targetRefs` và chỉ dùng thuộc tính L4 (`principals` - danh tính SPIFFE lấy từ chứng chỉ mTLS), nên được áp cho **mọi workload** trong namespace và do **ztunnel** thực thi ngay trên node. Mọi kết nối tới pod phải mang danh tính của waypoint (`cluster.local/ns/demo-app/sa/waypoint`) - tức là phải đi qua waypoint. Một pod "tò mò" trong cluster không thể gọi thẳng IP của pod để né JWT validation và routing rules ở trên. Với mô hình ambient, *bypass prevention* chỉ tốn một policy thay vì phải khóa từng pod.

Tóm lại, ba loại policy trong series được ba proxy khác nhau thực thi: `CUSTOM` ở ingress gateway, `ALLOW` (có `targetRefs` tới Service) ở waypoint, `DENY` không có `targetRefs` ở ztunnel. Thứ tự CUSTOM → DENY → ALLOW ở Phần 2 áp dụng *bên trong từng proxy*.

## Bước 5: Định tuyến theo header danh tính

Bản canary là một Service + Deployment riêng, giống hệt `demo-app-stable` ở Phần 1, chỉ khác là mount `canary.html`:

```yaml
apiVersion: v1
kind: Service
metadata:
  name: demo-app-canary
  namespace: demo-app
spec:
  selector:
    app: demo-app-canary
  ports:
    - port: 80
      targetPort: 80
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: demo-app-canary
  namespace: demo-app
spec:
  replicas: 1
  selector:
    matchLabels:
      app: demo-app-canary
  template:
    metadata:
      labels:
        app: demo-app-canary
    spec:
      containers:
        - name: nginx
          image: nginx:alpine
          ports:
            - containerPort: 80
          volumeMounts:
            - name: html
              mountPath: /usr/share/nginx/html/index.html
              subPath: canary.html
      volumes:
        - name: html
          configMap:
            name: app-content
```

Và đây là luật định tuyến:

```yaml
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: demo-app-waypoint
  namespace: demo-app
spec:
  parentRefs:
    - kind: Service
      group: ""
      name: demo-app-stable
      port: 80
  rules:
    - matches:
        - headers:
            - name: x-jwt-claims-early-access
              type: Exact
              value: "true"
      backendRefs:
        - name: demo-app-canary
          port: 80
    - backendRefs:
        - name: demo-app-stable
          port: 80
```

HTTPRoute này "gắn" vào service `demo-app-stable` (qua `parentRefs` trỏ tới Service - mô hình GAMMA của Gateway API cho traffic trong mesh) và được waypoint áp dụng cho mọi traffic tới service đó. Hai rule:

1. Header `x-jwt-claims-early-access` bằng `"true"` → forward tới service `demo-app-canary`.
2. Mọi request còn lại → `demo-app-stable` (route mặc định, luôn đứng sau).

> **Lưu ý: luôn ghi `group: ""` khi `parentRefs` trỏ tới Service.** Theo spec của Gateway API, `group` của parentRef mặc định là `gateway.networking.k8s.io`. Quên dòng này, route của bạn trỏ tới một "Service" thuộc group của Gateway API - thứ không tồn tại. Không có lỗi nào khi apply, waypoint chỉ đơn giản là bỏ qua route, và mọi người đều về `stable`. Luôn ghi rõ group rỗng khi trỏ tới Service, và kiểm tra `kubectl -n demo-app get httproute demo-app-waypoint -o yaml`: route đã gắn thành công sẽ có `status.parents` với condition `Accepted: True`.

Trong production, bạn có thể kết hợp thêm `backendRefs[].weight` để vừa canary theo claim, vừa canary theo phần trăm traffic cho những người còn lại.

## Bước 6: Gỡ header giả ngay tại edge

Mục tiêu đặt ra ở đầu bài là client không thể tự đưa mình vào canary. Bước 3 nói `outputClaimToHeaders` *ghi đè* header khi claim tồn tại. Khi claim **không tồn tại** - như với Bob - filter `jwt_authn` của Envoy trên Istio 1.30 bỏ header đó đi nếu token hợp lệ: gửi ID token của Bob kèm `x-jwt-claims-early-access: true` thẳng tới waypoint, không qua gateway, vẫn nhận `STABLE`. Tuy vậy, đó là hành vi bên trong proxy, tài liệu của Envoy chỉ nhắc tới một cách mơ hồ, và nó có thể đổi giữa các phiên bản. Đừng đặt cược mô hình bảo mật vào nó; hãy gỡ header ngay tại edge, trong route của ingress:

```yaml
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
    - filters:
        - type: RequestHeaderModifier
          requestHeaderModifier:
            remove:
              - x-jwt-claims-early-access
      backendRefs:
        - name: demo-app-stable
          port: 80
```

Như vậy mọi giá trị `x-jwt-claims-early-access` mà HTTPRoute trên waypoint nhìn thấy đều do chính waypoint ghi ra từ một JWT đã xác minh. Lưu ý giới hạn: bộ lọc này chỉ áp cho traffic đi vào qua `iam-gateway`. Bên trong mesh, rủi ro thật nằm ở token chứ không ở header: workload nào cầm được một ID token còn hạn của Alice đều vào được canary dưới danh nghĩa của cô ấy. Nếu điều đó quan trọng với bạn, hãy giới hạn ai được gọi service bằng AuthorizationPolicy, ví dụ chỉ chấp nhận request đến từ service account của `iam-gateway`.

## Ba lớp phòng thủ

Đặt tất cả cạnh nhau, mỗi lớp chặn một kiểu "đi cửa sau" khác nhau, còn Alice thì đi qua cả ba mà không hề hay biết:

{{< d2 src="defense-layers" alt="Ba lớp: iam-gateway chặn trình duyệt chưa đăng nhập và gỡ header giả, waypoint trả 403 cho pod trong cluster không có JWT, ztunnel reset kết nối gọi thẳng IP của pod; alice có session đi qua cả ba lớp tới pod canary" caption="Mỗi lớp thực thi ở một proxy khác nhau: gateway (L7, edge), waypoint (L7, trong mesh), ztunnel (L4, trên từng node)." >}}

## Demo A/B Testing

Đăng nhập bằng Alice ở một cửa sổ trình duyệt và bằng Bob ở một cửa sổ ẩn danh, rồi copy header `Cookie` của từng người như ở Phần 1. Từ phía ngoài cluster:

```bash
# Alice có claim early_access=true
$ curl -s -H "Cookie: $COOKIE_ALICE" https://demo-app.duynch.lab/
<h1>Welcome to Demo App - CANARY</h1>

# Bob không có claim
$ curl -s -H "Cookie: $COOKIE_BOB" https://demo-app.duynch.lab/
<h1>Welcome to Demo App - STABLE</h1>

# Bob tự gắn header "định tuyến": bị gỡ ở edge
$ curl -s -H "Cookie: $COOKIE_BOB" -H "x-jwt-claims-early-access: true" \
    https://demo-app.duynch.lab/
<h1>Welcome to Demo App - STABLE</h1>

# Không có session: dừng ngay ở edge, bị mời đi đăng nhập
$ curl -s -o /dev/null -w "%{http_code}\n" https://demo-app.duynch.lab/
302
```

Hai lớp còn lại chỉ thử được từ *trong* cluster. Dựng một pod `curl` trong một namespace ambient riêng:

```bash
$ kubectl create namespace debug
$ kubectl label namespace debug istio.io/dataplane-mode=ambient
$ kubectl -n debug run curl --image=curlimages/curl --command -- sleep infinity

# Không có JWT: waypoint chặn (Lớp 2)
$ kubectl -n debug exec curl -- curl -sS http://demo-app-stable.demo-app
RBAC: access denied
```

Để lấy ID token của Alice mà không cần trình duyệt, dùng password grant. Grant này yêu cầu bật **Direct access grants** cho client trong Keycloak - chỉ nên bật tạm trong lab - và phải xin `scope=openid` thì Keycloak mới trả về `id_token`:

```bash
$ ID_TOKEN=$(curl -s https://iam.duynch.lab/realms/demo-app/protocol/openid-connect/token \
    -d grant_type=password -d scope=openid \
    -d client_id=istio-oauth2-proxy -d client_secret=<KEYCLOAK-CLIENT-SECRET> \
    -d username=alice -d password='***' | jq -r .id_token)

# Có ID token của Alice: qua waypoint, route sang canary
$ kubectl -n debug exec curl -- curl -sS -H "Authorization: Bearer $ID_TOKEN" \
    http://demo-app-stable.demo-app
<h1>Welcome to Demo App - CANARY</h1>

# Gọi thẳng IP của pod, né waypoint: ztunnel cắt kết nối (Lớp 3)
$ POD_IP=$(kubectl -n demo-app get pod -l app=demo-app-canary -o jsonpath='{.items[0].status.podIP}')
$ kubectl -n debug exec curl -- curl -sS "http://$POD_IP"
curl: (56) Recv failure: Connection reset by peer
command terminated with exit code 56
```

Thử xong thì `kubectl delete namespace debug` và tắt lại Direct access grants.

## Checklist khi routing không phân luồng

1. **Claim không nằm trong ID token** (mapper chỉ bật "Add to access token", hoặc attribute chưa được khai báo trong User Profile) → mọi người về `stable`. Giải mã token bằng `jwt_payload` để chắc chắn.
2. **Quên label `istio.io/ingress-use-waypoint`** trên Service → traffic từ ingress không qua waypoint: `503` nếu đã có policy chặn đường vòng, hoặc mọi người về `stable` nếu chưa.
3. **`parentRefs` thiếu `group: ""`** → route không gắn vào service, waypoint bỏ qua nó trong im lặng.
4. **Tên header lệch một chữ** giữa `outputClaimToHeaders` và `HTTPRoute.matches.headers` → rule không match, mọi request rơi về route mặc định.
5. **istiod không tải được JWKS** (thường do CA nội bộ) → mọi request mang token đều nhận `401`.
6. **Policy chỉ gắn vào `demo-app-stable`** → `demo-app-canary` vẫn gọi được từ trong mesh mà không cần JWT.

## Kết luận

Series đến đây là hoàn chỉnh một vòng: **Phần 1** dựng nền tảng danh tính, **Phần 2** ép mọi request qua trạm ủy quyền tập trung, **Phần 3** khai thác danh tính để điều hướng traffic - với ba lớp phòng thủ đảm bảo không ai đi được cửa sau. Ứng dụng từ đầu tới cuối vẫn chỉ là một container nginx không biết gì về OIDC.

Từ ba mảnh ghép này, bạn có thể mở rộng thành multi-tenancy (routing theo claim `tenant`), release theo nhóm beta (claim `tier`), hoặc kết hợp thêm weight-based canary - tất cả đều chỉ là biến thể của một công thức: *Keycloak phát hành claim → Istio xác minh và trích xuất → route theo header*.

---
References:
- https://istio.io/latest/docs/ambient/usage/waypoint/
- https://istio.io/latest/docs/tasks/security/authentication/claim-to-header/
- https://istio.io/latest/docs/reference/config/security/request_authentication/
- https://istio.io/latest/docs/reference/config/security/authorization-policy/
- https://gateway-api.sigs.k8s.io/mesh/
- https://www.keycloak.org/docs/latest/server_admin/
