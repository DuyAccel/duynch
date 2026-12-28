---
title: "Phần 2: Centralized Authorization - Bảo vệ Internal Tools với Istio ExtAuthz"
date: 2024-09-03T10:00:00Z
draft: false
author: Nguyễn Châu Hiếu Duy
tags: ['Security', 'ServiceMesh', 'Keycloak']
series: ["Zero Trust in Practice"]
weight: 2
summary: "Hướng dẫn cấu hình Istio External Authorization (ExtAuthz) và OAuth2-Proxy để bảo vệ các trang web nội bộ như Longhorn, Redis Insight."
image: "cover.light.svg"
---

Ở Phần 1, nền tảng Identity đã sẵn sàng: Keycloak phát hành danh tính, OAuth2-Proxy giữ phiên đăng nhập, và Istio đã biết đến một external authorization provider. Bài này *ép* mọi request phải qua trạm kiểm soát đó trước khi được chạm vào ứng dụng - bằng `AuthorizationPolicy` với action `CUSTOM` (ExtAuthz).

## Đặt vấn đề: các công cụ nội bộ không biết tự bảo vệ mình

Các công cụ nội bộ như Longhorn Dashboard, Redis Insight hay các trang admin nhỏ lẻ có chung một vấn đề: **không có cơ chế Authentication "xịn"** - hoặc không có hẳn, hoặc chỉ có một password cài trong config. Đặt chúng ra internet (thậm chí chỉ là mạng nội bộ) là một rủi ro treo lơ lửng.

Có ba hướng giải quyết quen thuộc:

1. **Sửa ứng dụng** để tích hợp OIDC - với các dashboard vậy, gần như bất khả thi hoặc tốn công không đáng.
2. **Đứng một reverse-proxy** (nginx + oauth2-proxy) trước từng ứng dụng - mỗi app một cặp container, cấu hình lặp đi lặp lại.
3. **Để tầng mesh giữ cửa** - một rule tập trung, mọi application tự động được bảo vệ, dù nó có biết đăng nhập là gì hay không.

Bài này đi theo cách thứ ba: với Istio ExtAuthz, tầng mạng giữ cổng, còn ứng dụng không cần biết gì và không phải sửa dòng code nào.

{{< d2 src="centralized-gateway" alt="Một iam-gateway với một AuthorizationPolicy CUSTOM: các host demo-app, longhorn, redis-insight được oauth2-proxy kiểm tra trước khi tới ứng dụng; host không có trong danh sách đi thẳng" caption="Một gateway, một trạm kiểm soát, nhiều internal tool. Host nào nằm trong danh sách của policy thì phải qua OAuth2-Proxy; host ngoài danh sách không bị ảnh hưởng." >}}

## Luồng ExtAuthz hoạt động thế nào

Điểm mấu chốt: Envoy **không tự quyết** ai được vào. Với mỗi request, filter `ext_authz` của Envoy tạm giữ request lại, gửi một request kiểm tra tới OAuth2-Proxy (cùng method, cùng đường dẫn, kèm các header được khai báo trong `includeRequestHeadersInCheck`), rồi chờ câu trả lời. Quy tắc của Envoy rất đơn giản:

- OAuth2-Proxy trả **`200`** → *allow*: Envoy chép các header trong `headersToUpstreamOnAllow` từ response của OAuth2-Proxy sang request gốc rồi forward tới ứng dụng.
- OAuth2-Proxy trả **bất kỳ status nào khác** → *deny*: Envoy trả nguyên status và body đó cho trình duyệt, kèm các header trong `headersToDownstreamOnDeny`.

Chính quy tắc "khác 200 là deny" khiến mọi thứ vận hành trơn tru: một `302` của OAuth2-Proxy cũng là "deny", và nhờ `location` + `set-cookie` nằm trong `headersToDownstreamOnDeny` (Phần 1), lời từ chối đó đến tay trình duyệt dưới dạng một lệnh redirect sang trang đăng nhập.

{{< d2 src="ext-authz-flow" alt="Sequence diagram ba request: chưa có session thì check trả 302 sang Keycloak; ở callback chính check request đổi code lấy token và đặt cookie; khi session hợp lệ check trả 200 kèm Authorization và gateway forward tới demo-app" caption="Ba request liên tiếp của một người dùng mới. Bước 8-12: request callback được xử lý ngay *bên trong* request kiểm tra." >}}

Để ý nhóm thứ hai: khi trình duyệt quay về `/oauth2/callback`, request đó cũng đi qua `ext_authz`. OAuth2-Proxy nhận check request có đường dẫn `/oauth2/callback?code=...`, đổi code lấy token, rồi trả `302` kèm `Set-Cookie`. Với Envoy, đó vẫn là một "deny" - nên cookie session được giao cho trình duyệt ngay từ check request, request callback chưa bao giờ phải đi tới route `/oauth2`.

Thứ tự đánh giá policy của Istio cũng đáng nhớ: nếu có nhiều policy áp lên cùng một proxy, Istio xử lý theo thứ tự **CUSTOM → DENY → ALLOW**. ExtAuthz luôn được hỏi đầu tiên.

## Khai báo provider trong mesh config

Chưa cần làm gì mới - provider `oauth2-proxy` đã được khai báo trong `IstioOperator` ở Phần 1. Nếu bạn bỏ qua phần đó, đây là mảnh manifest cần có trong `meshConfig`:

```yaml
apiVersion: install.istio.io/v1alpha1
kind: IstioOperator
spec:
  meshConfig:
    extensionProviders:
      - name: oauth2-proxy
        envoyExtAuthzHttp:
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

Ba danh sách header ứng với ba "chặng" khác nhau của một request:

{{< d2 src="header-contract" alt="Sơ đồ ba danh sách header: includeRequestHeadersInCheck đi từ gateway tới oauth2-proxy, headersToUpstreamOnAllow đi tới ứng dụng khi được phép, headersToDownstreamOnDeny quay về trình duyệt khi bị từ chối" caption="Hợp đồng header của `envoyExtAuthzHttp`: header nào đi đâu, vào lúc nào." >}}

Sau khi cập nhật mesh config, kiểm tra istiod đã nhận provider chưa:

```bash
$ kubectl -n istio-system get configmap istio -o jsonpath='{.data.mesh}' \
    | grep -A3 'name: oauth2-proxy'
```

Bạn phải thấy block `oauth2-proxy` với đúng FQDN `oauth2-proxy.iam-staging.svc.cluster.local`. Lưu ý: provider chỉ là "khai báo"; filter `ext_authz` chưa xuất hiện trong cấu hình Envoy của gateway cho tới khi có một policy `CUSTOM` trỏ tới nó.

## Ép traffic qua trạm kiểm soát: AuthorizationPolicy

Đây là rule "giữ cổng" - một policy gắn trực tiếp vào Gateway API resource:

```yaml
apiVersion: security.istio.io/v1
kind: AuthorizationPolicy
metadata:
  name: req-auth-domains
  namespace: ingress-internal
spec:
  targetRefs:
    - kind: Gateway
      group: gateway.networking.k8s.io
      name: iam-gateway
  action: CUSTOM
  provider:
    name: oauth2-proxy
  rules:
    - to:
        - operation:
            hosts:
              - "demo-app.duynch.lab"
```

Đọc từng phần:

- `targetRefs` với `kind: Gateway`: policy được áp cho chính gateway, thay vì phải chọn workload bằng label selector kiểu cũ. Đây là cách gọn nhất để nói "mọi request đi qua gateway này".
- `action: CUSTOM` + `provider.name: oauth2-proxy`: thay vì tự quyết allow/deny, Envoy sẽ hỏi provider `oauth2-proxy` đã đăng ký trong `extensionProviders`.
- `rules[].to.operation.hosts`: chỉ các request tới host `demo-app.duynch.lab` mới bị đưa qua trạm kiểm soát. Một gateway có thể phục vụ nhiều domain; host nào không nằm trong rule thì không bị ảnh hưởng.

Apply xong, filter `ext_authz` sẽ xuất hiện trong listener của gateway (Deployment `iam-gateway-istio` mà Istio tạo từ Gateway ở Phần 1):

```bash
$ istioctl proxy-config listener deploy/iam-gateway-istio -n ingress-internal -o json \
    | grep -c envoy.filters.http.ext_authz
```

Kết quả khác `0` là được.

> **Lưu ý:** `provider.name` trong policy phải trùng chính xác với `extensionProviders[].name` trong mesh config. Nếu lệch, `kubectl apply` vẫn thành công và không có lỗi validation nào, nhưng mọi request tới host đều nhận **403 `RBAC: access denied`**: không tìm thấy provider thì Istio chọn fail-closed. Dấu vết duy nhất là một dòng cảnh báo trong log của istiod.

## Vì sao luồng redirect không tạo vòng lặp?

Trạm kiểm soát đứng trước cửa, vậy khi người dùng cần *đăng nhập*, request tới `/oauth2/*` có bị "check" ngược lại vô hạn không?

Câu trả lời nằm ở cách OAuth2-Proxy trả lời trong chế độ này. Nhớ lại từ Phần 1: `upstreams = ["static://200"]` + `reverse_proxy = "true"` khiến nó trở thành một auth service thuần túy:

- Session hợp lệ → trả `200`, Envoy cho qua.
- Chưa đăng nhập (kể cả khi path là `/oauth2/start`) → trả `302` kèm `Location` trỏ tới **Keycloak** - một endpoint *nằm ngoài* vòng kiểm soát của gateway. Không có vòng lặp: browser rời khỏi cluster, đăng nhập xong quay lại bằng authorization code.
- Request callback → như sơ đồ ở trên, chính check request xử lý callback và trả `302` + `Set-Cookie`. Trình duyệt quay về trang gốc, lần này mang theo cookie hợp lệ.

Vậy route `/oauth2` (`auth-route`) ở Phần 1 còn cần không? Vẫn cần: nó phục vụ luồng đăng nhập khi chưa có policy (như ở Phần 1), và các endpoint mà OAuth2-Proxy trả `200` - ví dụ `/oauth2/userinfo` - vẫn đi qua check rồi được route tới OAuth2-Proxy như một request bình thường.

Điều kiện để chuỗi này sống sót là `headersToDownstreamOnDeny` phải chứa `location` và `set-cookie`. Nếu thiếu, người dùng sẽ nhận một response trơ trụi thay vì được đưa tới trang đăng nhập.

## Demo thực tế

Khi policy đã vào vị trí, mọi thứ bắt đầu "cửa tự đóng":

```bash
# Chưa đăng nhập: bị chặn và được mời sang Keycloak
$ curl -sI https://demo-app.duynch.lab/ | head -2
HTTP/2 302
location: https://iam.duynch.lab/realms/demo-app/protocol/openid-connect/auth?client_id=istio-oauth2-proxy&...

# Đã đăng nhập (cookie từ Phần 1 vẫn hợp lệ vì cùng domain .duynch.lab)
$ curl -s -H "Cookie: $COOKIE" https://demo-app.duynch.lab/
<h1>Welcome to Demo App - STABLE</h1>
```

Trải nghiệm trên trình duyệt y hệt SSO: bấm vào bất kỳ internal tool nào của `.duynch.lab`, lần đầu sẽ bị đẩy qua trang đăng nhập của Keycloak, các lần sau vào thẳng luôn - cookie session được chia sẻ giữa các subdomain.

### Danh tính đi tới tận ứng dụng

Nhờ `headersToUpstreamOnAllow`, ứng dụng nhận được cả danh tính người gọi. Để "nhìn thấy" nó, tạm thay demo app bằng `traefik/whoami` - một container in ra mọi header nó nhận được:

```bash
$ kubectl -n demo-app create deployment whoami --image=traefik/whoami
$ kubectl -n demo-app expose deployment whoami --port=80
# tạm trỏ demo-app-route sang whoami
$ kubectl -n demo-app patch httproute demo-app-route --type=json \
    -p '[{"op":"replace","path":"/spec/rules/0/backendRefs/0/name","value":"whoami"}]'

$ curl -s -H "Cookie: $COOKIE" https://demo-app.duynch.lab/
Hostname: whoami-...
...
GET / HTTP/1.1
Host: demo-app.duynch.lab
Authorization: Bearer eyJhbGciOiJSUzI1NiIsInR5cCIgOiAiSldUIiwia2lkIiA6...
Cookie: _oauth2_proxy=...
X-Forwarded-Proto: https
...
```

Header `Authorization` chứa một JWT. Giải mã phần payload (đoạn giữa hai dấu chấm, mã hóa base64url) để xem bên trong:

```bash
$ jwt_payload() { local p; p=$(cut -d. -f2 | tr '_-' '/+'); while (( ${#p} % 4 )); do p+='='; done; base64 -d <<<"$p"; }

$ curl -s -H "Cookie: $COOKIE" https://demo-app.duynch.lab/ \
    | sed -n 's/^Authorization: Bearer //p' | tr -d '\r' \
    | jwt_payload | jq '{iss, aud, preferred_username, early_access}'
{
  "iss": "https://iam.duynch.lab/realms/demo-app",
  "aud": "istio-oauth2-proxy",
  "preferred_username": "alice",
  "early_access": true
}
```

`aud` là client ID của OAuth2-Proxy - dấu hiệu đây là **ID token** - và claim `early_access` mà ta tạo mapper ở Phần 1 đã nằm sẵn trong đó. Đây chính là thứ Phần 3 sẽ dùng. Nhớ trả `demo-app-route` về `demo-app-stable` và xóa `whoami` sau khi xem xong.

Còn các header `x-auth-request-*` trong whitelist thì sao? Chúng chỉ xuất hiện khi OAuth2-Proxy chạy với `set_xauthrequest = "true"` (khi đó có `X-Auth-Request-User`, `-Email`, `-Groups`, `-Preferred-Username`); cấu hình trong bài chưa bật nên chúng vắng mặt. `x-auth-request-tier` và `x-auth-request-tenant` không phải header chuẩn: OAuth2-Proxy không tự sinh ra chúng, muốn map một claim bất kỳ thành header phải dùng *alpha config* (`injectResponseHeaders` với `claimSource`). Chúng được để sẵn cho bài toán multi-tenancy; có trong whitelist mà không xuất hiện thì cũng không gây lỗi. Phần 3 đi theo cách khác: để Istio tự đọc claim từ JWT, sau khi chính Istio đã xác minh chữ ký.

## Thêm một internal tool mới

Khi muốn đưa thêm một công cụ (ví dụ `longhorn.duynch.lab`) vào sau trạm kiểm soát, đây là toàn bộ việc cần làm:

1. Thêm host vào `rules[].to.operation.hosts` của policy `req-auth-domains`.
2. Tạo HTTPRoute cho công cụ đó (namespace phải có label `networking-zone: internal`), và thêm hostname vào `auth-route` để các endpoint `/oauth2/*` của host mới tới được OAuth2-Proxy.
3. Thêm `https://longhorn.duynch.lab/oauth2/callback` vào **Valid redirect URIs** của client `istio-oauth2-proxy` trong Keycloak. OAuth2-Proxy dựng redirect URI theo host đang truy cập, nên mỗi host cần một callback riêng.
4. OAuth2-Proxy thì không cần sửa gì: `cookie_domains` và `whitelist_domains` đã phủ toàn bộ `.duynch.lab`.

## Checklist khi ExtAuthz không chạy

Các nguyên nhân thường gặp:

1. **Tên provider không khớp** giữa `extensionProviders` và `provider.name` → 403 `RBAC: access denied` cho mọi request.
2. **Sai FQDN Service** trong `envoyExtAuthzHttp.service` → gateway từ chối mọi request, log Envoy báo `ext_authz` không kết nối được.
3. **Quên `x-forwarded-*`** trong `includeRequestHeadersInCheck` → OAuth2-Proxy dựng sai redirect URI, redirect về `http://` hoặc host sai.
4. **Thiếu `location` / `set-cookie`** trong `headersToDownstreamOnDeny` → người dùng chỉ thấy trang lỗi, không bao giờ tới được trang đăng nhập.
5. **`cookie_domains` không phủ host** đang truy cập → user đăng nhập thành công nhưng quay lại app vẫn bị hỏi đăng nhập mãi (cookie không được gửi kèm).
6. **Keycloak báo `Invalid parameter: redirect_uri`** → host mới chưa được thêm callback vào Valid redirect URIs của client.

## Kết luận

Bây giờ mọi request đi qua `iam-gateway` tới host được khai báo đều phải xuất trình session hợp lệ trước khi được forward tới ứng dụng - centralized authorization đã hoạt động, và ứng dụng không hề hay biết mình được ai bảo vệ.

Còn một mảnh ghép nữa: hệ thống mới biết *ai* đăng nhập, chưa dùng danh tính đó vào việc gì. Phần cuối của series sẽ dùng chính ID token mà OAuth2-Proxy gửi đi trong header `Authorization` để Istio **định tuyến theo claim** - mở đường cho A/B testing và canary release theo đúng người dùng.

---
References:
- https://istio.io/latest/docs/tasks/security/authorization/authz-custom/
- https://istio.io/latest/docs/reference/config/security/authorization-policy/
- https://www.envoyproxy.io/docs/envoy/latest/configuration/http/http_filters/ext_authz_filter
- https://oauth2-proxy.github.io/oauth2-proxy/configuration/overview
