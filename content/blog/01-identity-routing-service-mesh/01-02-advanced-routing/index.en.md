---
title: "Part 3: Smart Routing - Advanced Routing in Istio based on JWT Claims"
date: 2024-09-04T10:00:00Z
draft: false
author: Nguyễn Châu Hiếu Duy
tags: ['Security', 'ServiceMesh', 'Keycloak']
series: ["Zero Trust in Practice"]
weight: 3
summary: "Route users by identity (JWT claims) for A/B testing and canary releases with Istio Ambient: waypoint, RequestAuthentication and HTTPRoute - without touching application code."
image: "cover.light.svg"
---

The previous two parts answered "*is this user allowed in?*". The final part of the series answers a more interesting question: "*which version of the application should this user be sent to?*".

A common way to run a canary: spin up the `canary` pods, then write an ingress rule saying "if the `X-Canary` header equals `true`, route to the new version". It works in testing, but it is a hole: anyone with `curl` or browser devtools can set that header. What we actually want is **identity-based routing** - the Identity Provider decides who gets the new feature, based on the user's profile, their group, or whether they are a beta tester.

The scenario for this post: Alice is an internal QA tester, flagged `early_access=true` in Keycloak. She must land on the `canary` version automatically, without doing anything special. Bob, like everybody else, stays on `stable`. No application code changes.

## The identity flow end-to-end

Before touching any config, understand the identity relay chain - if one link is missing, the routing never happens:

{{< d2 src="e2e-request" alt="Sequence diagram: the browser sends a request with its cookie, iam-gateway attaches the ID token through ext_authz and tunnels it over HBONE to the waypoint; the waypoint verifies the JWT, copies the claim to a header, checks the ALLOW policy and routes to the canary or stable pod" caption="One of Alice's requests from the browser to a pod. Steps 6a/6b are the two branches of the waypoint's HTTPRoute." >}}

1. **The edge intercept**: Alice opens `demo-app.duynch.lab`. The `CUSTOM` policy on `iam-gateway` (Part 2) asks OAuth2-Proxy: "*is she logged in?*". If not, the OIDC login of Part 1 happens.
2. **The token handoff**: with a valid session, OAuth2-Proxy answers `200` with `Authorization: Bearer <ID token>`. The gateway copies that header into the request (thanks to `headersToUpstreamOnAllow`). Alice's ID token contains `"early_access": true`.
3. **The ambient tunnel**: the `demo-app-stable` Service carries the label `istio.io/ingress-use-waypoint: "true"`, so instead of sending to the pods directly, the gateway wraps the request in an **HBONE** tunnel (HTTP CONNECT over mTLS, port `15008`) and sends it to the **waypoint**.
4. **The claim extraction**: inside the waypoint, `RequestAuthentication` verifies the JWT signature against Keycloak's JWKS and copies the `early_access` claim into the header `x-jwt-claims-early-access: true`.
5. **The identity check**: an `AuthorizationPolicy` (ALLOW) only lets through requests with a valid JWT from realm `demo-app`.
6. **The route**: the `HTTPRoute` sees the header equal to `"true"` → sends the request to `demo-app-canary`; everyone else falls back to `demo-app-stable`. On the last hop, ztunnel only accepts connections carrying the waypoint's identity.

The first link already exists from Part 1: OAuth2-Proxy runs with `set_authorization_header = "true"`, and in Part 2 we saw the ID token reach the application with our own eyes. All that remains is to let Istio read and use it.

## Step 1: The early_access claim in the ID token

Istio cannot route on something it cannot see, so the JWT must carry the claim. Part 1 prepared it: the `early_access` attribute is declared in the realm's User Profile, a **User Attribute** mapper on the `istio-oauth2-proxy` client has **Add to ID token: On**, Alice has the attribute and Bob does not. Here is the whole journey of that claim:

{{< d2 src="claim-lineage" alt="Alice's early_access attribute is mapped into the ID token, OAuth2-Proxy keeps the token in its session and the gateway sends it as a Bearer token; the waypoint verifies it, copies the claim to a header and the HTTPRoute sends the request to demo-app-canary" caption="From a user attribute to a routing decision: every hop is owned by the infrastructure, none by the client." >}}

> **Note: the claim must be in the ID token.** Many guides put the claim into the *access token*, but OAuth2-Proxy's `set_authorization_header` puts the **ID token** into the `Authorization` header. If your mapper only has "Add to access token" on, Istio still verifies the JWT successfully - it just never sees the claim, and everybody lands on `stable`. Check quickly with the `jwt_payload` function from Part 2. And don't add `pass_access_token` or `pass_authorization_header` "just in case": in auth-check mode they only affect the request OAuth2-Proxy sends to its own upstream (`static://200`), not what Envoy forwards - remove them so the config does not mislead anyone.

If you want a whole group of beta testers on the canary, set the `early_access` attribute on a **group** instead of editing every user: the User Attribute mapper also reads attributes a user inherits from their groups.

## Step 2: The waypoint and the path of ingress traffic

In ambient mode there are no sidecars anymore. The ztunnel on every node only does L4 (mTLS, identity, L4 policy); all L7 processing (JWT verification, header manipulation, routing) happens in a **waypoint proxy** - a Gateway API Gateway with `gatewayClassName: istio-waypoint`. It was created in Part 1:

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

Namespace `demo-app` carries the label `istio.io/use-waypoint: waypoint`, so all traffic **from inside the mesh** to the services of this namespace passes through it.

One more path needs handling: traffic from the **ingress gateway**. By default, requests entering through the gateway do *not* pass the destination service's waypoint - the gateway is already an L7 proxy, so Istio lets it send straight to the pods. That is why the `demo-app-stable` Service carries:

```yaml
labels:
  istio.io/ingress-use-waypoint: "true"
```

{{< d2 src="ingress-waypoint" alt="Two cases side by side: without the label the gateway tunnels straight to the pod, skips the waypoint and is reset by ztunnel; with the label the gateway sends to the waypoint, which applies JWT checks and routing before ztunnel lets it reach the pod" caption="The same browser request with and without `istio.io/ingress-use-waypoint`." >}}

The label is Beta; on Services it has existed since the Istio 1.2x releases, and from 1.25 it can also be set on a namespace. Check the docs for the exact version you run.

> **Note: the `istio.io/ingress-use-waypoint` label is required.** Ambient mesh runs on explicit intent: without this label, the gateway skips the waypoint and tunnels straight to the pods. If you already have the bypass-prevention policy from Step 4, ztunnel resets the connection and the browser gets a `503`. If not, the outcome is even harder to spot: RequestAuthentication and the HTTPRoute are silently skipped - the browser always sees `STABLE`, while `curl` from a pod in the mesh is routed correctly.

## Step 3: RequestAuthentication - verify and "extract" the claim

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

For every request to these two services, the waypoint does three things:

1. **JWT verification** of the `Authorization` header - issuer, expiry and signature are checked against Keycloak's JWKS. Broken, expired or wrong-issuer tokens get a `401` right at the authentication layer.
2. **Claim extraction**: the value of the `early_access` claim (a boolean) is written into the header `x-jwt-claims-early-access` as the string `"true"`. If the request already had a header with that name, it is overwritten.
3. **Attaching an identity** to the request (a *request principal* of the form `<issuer>/<sub>`) for the AuthorizationPolicy in Step 4.

Two details that are easy to miss:

- `targetRefs` points at the **Service**, not at workloads - the policy follows the service no matter how many pods scale up behind it. The policy targets `demo-app-canary` too: if it only targeted `demo-app-stable`, a pod in the mesh calling `demo-app-canary` directly would never have its JWT checked.
- **RequestAuthentication does not reject requests without a token.** It only rejects *bad* tokens; a request with no token at all passes through, just without an identity. Requiring an identity is Step 4's job.

One more thing related to the internal CA from Part 1: by default **istiod** (not the waypoint) downloads the JWKS from `jwksUri` and pushes it to the proxies. With Keycloak on an internal CA, istiod must trust that CA too; otherwise it cannot fetch the public keys and *every* token is rejected with `401`. When you see that symptom, read the istiod log first. The alternative is to inline the JWKS in the `jwks` field of `jwtRules`, at the price of updating it yourself whenever Keycloak rotates its keys.

## Step 4: AuthorizationPolicy - require an identity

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

`requestPrincipals` only matches requests carrying a valid JWT from the matching issuer. Once a service has an `ALLOW` policy, every request that matches no rule is denied - a default-deny effect: no valid JWT from realm `demo-app`, no way into the service. Putting Steps 3 and 4 together, these are all the decisions the waypoint makes for a request:

{{< d2 src="waypoint-decisions" alt="Flowchart inside the waypoint: without a token the request continues but the ALLOW policy returns 403; an invalid token gets 401; a valid token has its claim copied to a header, passes ALLOW and is routed to canary when the header equals true, otherwise to stable" caption="Processing order inside the waypoint: RequestAuthentication (jwt_authn) → AuthorizationPolicy (rbac) → HTTPRoute (router)." >}}

The final layer of defense - blocking the shortcut:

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

This policy differs from the two above in *where it is enforced*. It has no `targetRefs` and only uses L4 attributes (`principals` - the SPIFFE identity taken from the mTLS certificate), so it applies to **every workload** in the namespace and is enforced by **ztunnel** right on the node. Every connection to a pod must carry the waypoint's identity (`cluster.local/ns/demo-app/sa/waypoint`) - meaning it must pass through the waypoint. A "curious" pod in the cluster cannot dial a pod IP to dodge the JWT validation and routing rules above. With the ambient model, *bypass prevention* costs one policy instead of locking down each pod.

In short, the three kinds of policy in this series are enforced by three different proxies: `CUSTOM` at the ingress gateway, `ALLOW` (with `targetRefs` to Services) at the waypoint, `DENY` without `targetRefs` at ztunnel. The CUSTOM → DENY → ALLOW order from Part 2 applies *within each proxy*.

## Step 5: Routing by identity header

The canary is a separate Service + Deployment, identical to `demo-app-stable` from Part 1 except that it mounts `canary.html`:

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

And here is the routing rule:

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

This HTTPRoute "attaches" to the service `demo-app-stable` (via `parentRefs` pointing at the Service - the Gateway API GAMMA model for in-mesh traffic) and is applied by the waypoint to all traffic towards it. Two rules:

1. Header `x-jwt-claims-early-access` equals `"true"` → forward to service `demo-app-canary`.
2. Everything else → `demo-app-stable` (the default route, always last).

> **Note: always write `group: ""` when `parentRefs` points at a Service.** Per the Gateway API spec, a parentRef's `group` defaults to `gateway.networking.k8s.io`. Forget that line and your route points at a "Service" in the Gateway API group - which does not exist. Nothing fails on apply; the waypoint simply ignores the route and everybody lands on `stable`. Always spell out the empty group when targeting a core Service, and check `kubectl -n demo-app get httproute demo-app-waypoint -o yaml`: an attached route has `status.parents` with the condition `Accepted: True`.

In production you can add `backendRefs[].weight` to combine claim-based canary with a percentage-based canary for everybody else.

## Step 6: Strip forged headers at the edge

The goal set at the top is that a client cannot put itself on the canary. Step 3 said `outputClaimToHeaders` *overwrites* the header when the claim exists. When the claim is **absent** - as for Bob - Envoy's `jwt_authn` filter on Istio 1.30 drops the header as long as the token is valid: Bob's ID token plus `x-jwt-claims-early-access: true`, sent straight to the waypoint without the gateway, still gets `STABLE`. That is proxy-internal behavior, though: Envoy's documentation only hints at it, and it can change between versions. Don't bet the security model on it; remove the header right at the edge, in the ingress route:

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

Now every `x-jwt-claims-early-access` value the waypoint's HTTPRoute sees was written by the waypoint itself from a verified JWT. One limit: this filter only covers traffic entering through `iam-gateway`. Inside the mesh the real risk is the token, not the header: any workload holding an unexpired ID token of Alice's gets the canary in her name. If that matters to you, restrict who may call the service with an AuthorizationPolicy, for example only requests from the `iam-gateway` service account.

## Three layers of defense

Put side by side, each layer blocks a different kind of back door, while Alice passes all three without noticing:

{{< d2 src="defense-layers" alt="Three layers: iam-gateway stops unauthenticated browsers and strips the forged header, the waypoint returns 403 to an in-cluster pod without a JWT, ztunnel resets a connection that dials a pod IP directly; alice with a session passes all three to the canary pod" caption="Each layer is enforced by a different proxy: the gateway (L7, edge), the waypoint (L7, in-mesh), ztunnel (L4, on every node)." >}}

## The A/B demo

Log in as Alice in one browser window and as Bob in a private window, then copy each one's `Cookie` header as in Part 1. From outside the cluster:

```bash
# Alice has early_access=true
$ curl -s -H "Cookie: $COOKIE_ALICE" https://demo-app.duynch.lab/
<h1>Welcome to Demo App - CANARY</h1>

# Bob has no claim
$ curl -s -H "Cookie: $COOKIE_BOB" https://demo-app.duynch.lab/
<h1>Welcome to Demo App - STABLE</h1>

# Bob sets the "routing" header himself: stripped at the edge
$ curl -s -H "Cookie: $COOKIE_BOB" -H "x-jwt-claims-early-access: true" \
    https://demo-app.duynch.lab/
<h1>Welcome to Demo App - STABLE</h1>

# No session: stopped at the edge and sent to log in
$ curl -s -o /dev/null -w "%{http_code}\n" https://demo-app.duynch.lab/
302
```

The other two layers can only be tested from *inside* the cluster. Start a `curl` pod in a separate ambient namespace:

```bash
$ kubectl create namespace debug
$ kubectl label namespace debug istio.io/dataplane-mode=ambient
$ kubectl -n debug run curl --image=curlimages/curl --command -- sleep infinity

# No JWT: blocked by the waypoint (Layer 2)
$ kubectl -n debug exec curl -- curl -sS http://demo-app-stable.demo-app
RBAC: access denied
```

To get Alice's ID token without a browser, use the password grant. It requires **Direct access grants** to be enabled on the client in Keycloak - only enable it temporarily in a lab - and you must request `scope=openid`, otherwise Keycloak returns no `id_token`:

```bash
$ ID_TOKEN=$(curl -s https://iam.duynch.lab/realms/demo-app/protocol/openid-connect/token \
    -d grant_type=password -d scope=openid \
    -d client_id=istio-oauth2-proxy -d client_secret=<KEYCLOAK-CLIENT-SECRET> \
    -d username=alice -d password='***' | jq -r .id_token)

# With Alice's ID token: passes the waypoint, routed to canary
$ kubectl -n debug exec curl -- curl -sS -H "Authorization: Bearer $ID_TOKEN" \
    http://demo-app-stable.demo-app
<h1>Welcome to Demo App - CANARY</h1>

# Dialing the pod IP to skip the waypoint: ztunnel resets it (Layer 3)
$ POD_IP=$(kubectl -n demo-app get pod -l app=demo-app-canary -o jsonpath='{.items[0].status.podIP}')
$ kubectl -n debug exec curl -- curl -sS "http://$POD_IP"
curl: (56) Recv failure: Connection reset by peer
command terminated with exit code 56
```

When you are done, `kubectl delete namespace debug` and switch Direct access grants off again.

## Checklist when routing does not split traffic

1. **The claim is not in the ID token** (the mapper only has "Add to access token", or the attribute is not declared in the User Profile) → everybody lands on `stable`. Decode the token with `jwt_payload` to be sure.
2. **Missing `istio.io/ingress-use-waypoint`** on the Service → ingress traffic skips the waypoint: `503` if the bypass-prevention policy exists, or everybody on `stable` if not.
3. **`parentRefs` without `group: ""`** → the route never attaches to the service and the waypoint silently ignores it.
4. **Header name off by one character** between `outputClaimToHeaders` and `HTTPRoute.matches.headers` → the rule never matches and everything falls to the default route.
5. **istiod cannot fetch the JWKS** (usually the internal CA) → every request carrying a token gets `401`.
6. **Policies only target `demo-app-stable`** → `demo-app-canary` is still reachable from inside the mesh without a JWT.

## Conclusion

The series is now complete in one loop: **Part 1** built the identity foundation, **Part 2** forced every request through a centralized authorization checkpoint, **Part 3** used the identity to steer traffic - with three layers of defense so nobody can take a back door. From start to finish, the application is still a plain nginx container that knows nothing about OIDC.

From these three pieces you can extend to multi-tenancy (routing on a `tenant` claim), beta-group releases (a `tier` claim), or combine percentage-based canary - all variants of one recipe: *Keycloak issues the claim → Istio verifies and extracts it → route by header*.

---
References:
- https://istio.io/latest/docs/ambient/usage/waypoint/
- https://istio.io/latest/docs/tasks/security/authentication/claim-to-header/
- https://istio.io/latest/docs/reference/config/security/request_authentication/
- https://istio.io/latest/docs/reference/config/security/authorization-policy/
- https://gateway-api.sigs.k8s.io/mesh/
- https://www.keycloak.org/docs/latest/server_admin/
