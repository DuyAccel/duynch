---
title: "Part 2: Centralized Authorization - Protecting Internal Tools with Istio ExtAuthz"
date: 2024-09-03T10:00:00Z
draft: false
author: Nguyễn Châu Hiếu Duy
tags: ['Security', 'ServiceMesh', 'Keycloak']
series: ["Zero Trust in Practice"]
weight: 2
summary: "How to configure Istio External Authorization (ExtAuthz) and OAuth2-Proxy to protect internal web apps such as Longhorn or Redis Insight."
image: "cover.light.svg"
---

In Part 1, the Identity foundation was ready: Keycloak issues identities, OAuth2-Proxy holds the session, and Istio knows about an external authorization provider. This part *forces* every request through that checkpoint before it can touch the application - using an `AuthorizationPolicy` with the `CUSTOM` action (ExtAuthz).

## The problem: internal tools cannot protect themselves

Internal tools such as Longhorn Dashboard, Redis Insight and small admin pages share one problem: **no proper Authentication** - either none at all, or just a password sitting in a config file. Exposing them to the network (even only the internal one) is risk floating in mid-air.

There are three familiar ways out:

1. **Modify the application** to integrate OIDC - for dashboards like these, nearly impossible or not worth the effort.
2. **Put a reverse-proxy** (nginx + oauth2-proxy) in front of each app - one pair of containers per app, duplicated configuration everywhere.
3. **Let the mesh hold the door** - one centralized rule, every application automatically protected, whether it knows what "login" means or not.

This part takes option three: with Istio ExtAuthz, the network layer is the gatekeeper and the application needs no changes at all.

{{< d2 src="centralized-gateway" alt="One iam-gateway with one CUSTOM AuthorizationPolicy: the demo-app, longhorn and redis-insight hosts are checked by oauth2-proxy before reaching the apps; a host that is not listed goes straight through" caption="One gateway, one checkpoint, many internal tools. Hosts listed in the policy must pass OAuth2-Proxy; other hosts are untouched." >}}

## How the ExtAuthz flow works

The key point: Envoy **does not decide by itself** who gets in. For every request, Envoy's `ext_authz` filter holds the request, sends a check request to OAuth2-Proxy (same method, same path, plus the headers listed in `includeRequestHeadersInCheck`) and waits for the answer. Envoy's rule is simple:

- OAuth2-Proxy answers **`200`** → *allow*: Envoy copies the headers listed in `headersToUpstreamOnAllow` from OAuth2-Proxy's response into the original request and forwards it to the application.
- OAuth2-Proxy answers **any other status** → *deny*: Envoy returns that status and body to the browser, together with the headers listed in `headersToDownstreamOnDeny`.

This "anything but 200 is a deny" rule is what makes the whole thing work: a `302` from OAuth2-Proxy is also a "deny", and because `location` + `set-cookie` are in `headersToDownstreamOnDeny` (Part 1), that denial reaches the browser as a redirect to the login page.

{{< d2 src="ext-authz-flow" alt="Sequence diagram of three requests: without a session the check returns 302 to Keycloak; on the callback the check request itself exchanges the code and sets the cookie; with a valid session the check returns 200 with Authorization and the gateway forwards to demo-app" caption="Three consecutive requests of a new user. Steps 8-12: the callback is handled *inside* the check request." >}}

Look at the second group: when the browser comes back to `/oauth2/callback`, that request also goes through `ext_authz`. OAuth2-Proxy receives a check request for `/oauth2/callback?code=...`, exchanges the code for tokens and answers `302` with `Set-Cookie`. For Envoy that is still a "deny" - so the session cookie reaches the browser straight from the check request, and the callback request never needs the `/oauth2` route.

Istio's policy evaluation order is also worth memorizing: when several policies apply to the same proxy, Istio evaluates them in the order **CUSTOM → DENY → ALLOW**. ExtAuthz is always asked first.

## Declaring the provider in the mesh config

Nothing new is needed here - the `oauth2-proxy` provider was declared in the `IstioOperator` in Part 1. If you skipped that part, here is the manifest fragment that belongs in `meshConfig`:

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

The three header lists map to three different legs of a request:

{{< d2 src="header-contract" alt="Diagram of the three header lists: includeRequestHeadersInCheck goes from the gateway to oauth2-proxy, headersToUpstreamOnAllow goes to the app when allowed, headersToDownstreamOnDeny goes back to the browser when denied" caption="The header contract of `envoyExtAuthzHttp`: which header goes where, and when." >}}

After updating the mesh config, check that istiod picked up the provider:

```bash
$ kubectl -n istio-system get configmap istio -o jsonpath='{.data.mesh}' \
    | grep -A3 'name: oauth2-proxy'
```

You should see the `oauth2-proxy` block with the exact FQDN `oauth2-proxy.iam-staging.svc.cluster.local`. Note: a provider is only a declaration; the `ext_authz` filter does not appear in the gateway's Envoy config until a `CUSTOM` policy points at it.

## Forcing traffic through the checkpoint: AuthorizationPolicy

This is the "gatekeeping" rule - a policy attached directly to a Gateway API resource:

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

Piece by piece:

- `targetRefs` with `kind: Gateway`: the policy applies to the gateway itself, instead of selecting workloads with the old label selector. This is the cleanest way to say "every request passing through this gateway".
- `action: CUSTOM` + `provider.name: oauth2-proxy`: instead of deciding allow/deny itself, Envoy asks the `oauth2-proxy` provider registered in `extensionProviders`.
- `rules[].to.operation.hosts`: only requests to host `demo-app.duynch.lab` go through the checkpoint. A gateway can serve several domains; hosts not in this rule are unaffected.

Once applied, the `ext_authz` filter shows up in the gateway's listeners (the `iam-gateway-istio` Deployment that Istio created from the Gateway in Part 1):

```bash
$ istioctl proxy-config listener deploy/iam-gateway-istio -n ingress-internal -o json \
    | grep -c envoy.filters.http.ext_authz
```

Anything other than `0` is good.

> **Note:** `provider.name` in the policy must match `extensionProviders[].name` in the mesh config exactly. If it does not, `kubectl apply` still succeeds with no validation error, but every request to the host gets **403 `RBAC: access denied`**: when the provider cannot be found, Istio fails closed. The only trace is a warning line in the istiod log.

## Why the redirect flow does not loop

The checkpoint stands in front of the door, so when a user needs to *log in*, doesn't a request to `/oauth2/*` get checked back into an infinite loop?

The answer lies in how OAuth2-Proxy responds in this mode. Recall from Part 1: `upstreams = ["static://200"]` + `reverse_proxy = "true"` turn it into a pure auth service:

- Valid session → returns `200`, Envoy lets it pass.
- Not logged in (even if the path is `/oauth2/start`) → returns `302` with a `Location` pointing to **Keycloak** - an endpoint *outside* the gateway's reach. No loop: the browser leaves the cluster, logs in and comes back with an authorization code.
- The callback → as in the diagram above, the check request itself handles the callback and answers `302` + `Set-Cookie`. The browser goes back to the original page, this time with a valid cookie.

So is the `/oauth2` route (`auth-route`) from Part 1 still needed? Yes: it serves the login flow when no policy exists yet (as in Part 1), and endpoints for which OAuth2-Proxy answers `200` - `/oauth2/userinfo`, for example - pass the check and are then routed to OAuth2-Proxy like a normal request.

The condition for this chain to survive is that `headersToDownstreamOnDeny` contains `location` and `set-cookie`. If they are missing, users only ever see a bare response instead of being taken to the login page.

## The demo

Once the policy is in place, the door starts closing by itself:

```bash
# Not logged in: blocked and invited to Keycloak
$ curl -sI https://demo-app.duynch.lab/ | head -2
HTTP/2 302
location: https://iam.duynch.lab/realms/demo-app/protocol/openid-connect/auth?client_id=istio-oauth2-proxy&...

# Logged in (the cookie from Part 1 is still valid - same .duynch.lab domain)
$ curl -s -H "Cookie: $COOKIE" https://demo-app.duynch.lab/
<h1>Welcome to Demo App - STABLE</h1>
```

The browser experience is exactly SSO: clicking any internal tool of `.duynch.lab` sends you through the Keycloak login page the first time, and straight in every time after that - the session cookie is shared across subdomains.

### The identity travels all the way to the app

Thanks to `headersToUpstreamOnAllow`, the application receives the caller's identity. To "see" it, temporarily replace the demo app with `traefik/whoami` - a container that prints every header it receives:

```bash
$ kubectl -n demo-app create deployment whoami --image=traefik/whoami
$ kubectl -n demo-app expose deployment whoami --port=80
# temporarily point demo-app-route at whoami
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

The `Authorization` header carries a JWT. Decode its payload (the base64url segment between the two dots) to look inside:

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

`aud` is OAuth2-Proxy's client ID - the sign of an **ID token** - and the `early_access` claim from the mapper we created in Part 1 is already in there. This is exactly what Part 3 uses. Remember to point `demo-app-route` back at `demo-app-stable` and delete `whoami` afterwards.

What about the `x-auth-request-*` headers in the whitelist? They only appear when OAuth2-Proxy runs with `set_xauthrequest = "true"` (which yields `X-Auth-Request-User`, `-Email`, `-Groups`, `-Preferred-Username`); the config in this post does not enable it, so they are absent. `x-auth-request-tier` and `x-auth-request-tenant` are not standard headers: OAuth2-Proxy never generates them by itself, and mapping an arbitrary claim to a header requires its *alpha config* (`injectResponseHeaders` with a `claimSource`). They are kept for a multi-tenancy use case; having them in the whitelist does no harm. Part 3 takes another road: let Istio read the claim from the JWT itself, after Istio has verified its signature.

## Adding another internal tool

To put another tool (say `longhorn.duynch.lab`) behind the checkpoint, this is the whole job:

1. Add the host to `rules[].to.operation.hosts` of the `req-auth-domains` policy.
2. Create an HTTPRoute for the tool (its namespace needs the `networking-zone: internal` label), and add the hostname to `auth-route` so the new host's `/oauth2/*` endpoints reach OAuth2-Proxy.
3. Add `https://longhorn.duynch.lab/oauth2/callback` to the **Valid redirect URIs** of the `istio-oauth2-proxy` client in Keycloak. OAuth2-Proxy builds the redirect URI from the host being visited, so every host needs its own callback.
4. Nothing changes on OAuth2-Proxy: `cookie_domains` and `whitelist_domains` already cover all of `.duynch.lab`.

## Checklist when ExtAuthz does not work

The usual causes:

1. **Provider name mismatch** between `extensionProviders` and `provider.name` → 403 `RBAC: access denied` for every request.
2. **Wrong Service FQDN** in `envoyExtAuthzHttp.service` → the gateway rejects every request, the Envoy log says `ext_authz` cannot connect.
3. **Missing `x-forwarded-*`** in `includeRequestHeadersInCheck` → OAuth2-Proxy builds a wrong redirect URI, redirecting to `http://` or the wrong host.
4. **Missing `location` / `set-cookie`** in `headersToDownstreamOnDeny` → users only see an error page and never reach the login page.
5. **`cookie_domains` does not cover the host** being visited → login succeeds but returning to the app keeps asking to log in again (the cookie is not sent along).
6. **Keycloak shows `Invalid parameter: redirect_uri`** → the new host's callback is missing from the client's Valid redirect URIs.

## Conclusion

Every request through `iam-gateway` to a declared host must now present a valid session before being forwarded - centralized authorization works, and the application has no idea who protects it.

One piece is still missing: the system now knows *who* logged in, but does nothing with that identity yet. The final part of the series uses the very ID token that OAuth2-Proxy sends in the `Authorization` header so that Istio can **route by claims** - opening the door to A/B testing and identity-based canary releases.

---
References:
- https://istio.io/latest/docs/tasks/security/authorization/authz-custom/
- https://istio.io/latest/docs/reference/config/security/authorization-policy/
- https://www.envoyproxy.io/docs/envoy/latest/configuration/http/http_filters/ext_authz_filter
- https://oauth2-proxy.github.io/oauth2-proxy/configuration/overview
