---
title: "Zero Trust in Practice: Master Istio Security with Keycloak"
date: 2024-09-01T13:59:07Z
draft: false
author: Nguyễn Châu Hiếu Duy
tags: ['Security', 'ServiceMesh', 'Keycloak']
series: ["Zero Trust in Practice"]
summary: "Series hướng dẫn kết hợp Keycloak + OAuth2-Proxy với Istio để triển khai Zero Trust Architecture. Cung cấp giải pháp Authentication tập trung cho internal tools và định tuyến nâng cao dựa trên danh tính người dùng (JWT Claims)."
image: "cover.light.svg"
---

Chào mừng bạn đến với Series **Zero Trust in Practice: Master Istio Security with Keycloak**. 

Trong môi trường Cloud Native hiện đại, việc bảo mật không chỉ dừng lại ở vòng ngoài (Perimeter Security) mà cần áp dụng sâu vào tầng mạng của ứng dụng (Service Mesh). Series này được thiết kế để giúp bạn hiểu và triển khai các kỹ thuật bảo mật chuyên sâu của Istio kết hợp với sức mạnh của Keycloak (Identity Provider).

### Mục tiêu của Series

1. **Identity Foundation:** Xây dựng nền tảng Identity vững chắc với Keycloak và tích hợp nó vào Istio thông qua OAuth2-Proxy.
2. **Centralized Authorization:** Thiết lập một cổng ủy quyền tập trung (ExtAuthz) để bảo vệ các ứng dụng nội bộ (như Longhorn Dashboard, Redis Insight) - những công cụ vốn dĩ không có cơ chế Authentication mạnh mẽ.
3. **Smart Routing:** Nâng tầm khả năng điều hướng traffic của Istio bằng cách dựa vào **danh tính thực sự** của người dùng (JWT Claims) thay vì các header HTTP tĩnh, phục vụ cho các bài toán A/B Testing hoặc Multi-tenancy.

> **Lưu ý:** Series này đòi hỏi kiến thức cơ bản về Kubernetes, Istio ambient mode, Kubernetes Gateway API (series dùng `Gateway`/`HTTPRoute` thay cho `VirtualService`) và các khái niệm về OpenID Connect (OIDC). Tất cả file manifest (YAML) cấu hình sẽ được giải thích chi tiết trong từng bài viết, kèm sơ đồ luồng cho từng bước.
