---
title: "Zero Trust in Practice: Master Istio Security with Keycloak"
date: 2024-09-01T13:59:07Z
draft: false
author: Nguyễn Châu Hiếu Duy
tags: ['Security', 'ServiceMesh', 'Keycloak']
series: ["Zero Trust in Practice"]
summary: "This series combines Keycloak, OAuth2-Proxy and Istio to implement a Zero Trust architecture: centralized authentication for internal/legacy tools and advanced routing based on user identity (JWT claims)."
image: "cover.light.svg"
---

When I started my career as a System Administrator in the banking industry over a year ago, I realized that security was far more than just another requirement—it became my primary focus. Ensuring compliance with PCI DSS standards exposed me to real-world security challenges and sparked my interest in cybersecurity.

During application development, our engineers frequently required third-party tools such as **Redis Insight** and **Mermaid Live Editor**. Rather than allowing individual installations on managed workstations, I proposed hosting these tools centrally to reduce supply-chain risks, simplify maintenance, and enforce consistent security policies. The primary challenge was that most of these applications lacked enterprise-ready features such as authentication and tenant isolation. To solve this, I designed a centralized authentication gateway with multi-tenancy support, enabling multiple teams to securely access services while maintaining strict data isolation.

### In this series, I will cover:

1. **[Identity Foundation](./01-00-identity-foundation/):** An introduction to the core architecture components and the configuration required to integrate Keycloak with OAuth2 Proxy.
2. **[Centralized Authentication and Authorization](./01-01-centralized-authorzation/):** How to integrate these identity services with Istio Service Mesh and enforce authentication for internal tools and applications.
3. **[Advanced Routing](./01-02-advanced-routing/):** Real-world use cases for implementing advanced routing based on user attributes, enabling scenarios such as A/B testing, canary deployments, and multi-tenant environments.


> **Attention:** This series requires basic knowledge of Kubernetes, Istio ambient mode and the Kubernetes Gateway API (I use `Gateway`/`HTTPRoute` instead of the `VirtualService` CRD), plus a running Keycloak. Every manifest is explained in its post, with a flow diagram for each step.
