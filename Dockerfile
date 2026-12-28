# Stage 1: Build the Hugo static site
FROM ghcr.io/gohugoio/hugo:v0.164.0 AS builder

# Switch to root user to prevent permission issues when acquiring build locks
USER root

# Set working directory
WORKDIR /src

# Copy all project files
COPY . .

# Build the site
RUN hugo --minify --gc

# Every error page nginx/default.conf names must have been built, in both
# languages; otherwise nginx would fall back to its own default page.
RUN for page in $(grep -oE 'errors/[0-9]{3}\.html' nginx/default.conf | sort -u); do \
      for file in "public/$page" "public/en/$page"; do \
        [ -s "$file" ] || { echo "nginx/default.conf names $file, which Hugo did not build" >&2; exit 1; }; \
      done; \
    done

# Stage 2: Serve the site using unprivileged Nginx (Secure by default, non-root)
# alpine-slim: nginx and about 20 packages, nothing a static site does not use
# (the Debian -perl variant carried perl, njs and ~150 packages, and with them
# hundreds of known CVEs).
FROM ghcr.io/nginx/nginx-unprivileged:1.31.11-alpine-slim
# Temporarily switch to root to apply the security fixes published since the
# base image was built; CI's Trivy scan fails on any fixed HIGH/CRITICAL CVE.
USER root

RUN apk upgrade --no-cache \
    && rm -f /usr/share/nginx/html/50x.html

# Server config: error pages, relative redirects (nginx/default.conf)
COPY nginx/default.conf /etc/nginx/conf.d/default.conf

# Copy the built output from Stage 1 to Nginx HTML directory and set ownership to nginx user (UID 101)
COPY --from=builder --chown=101:101 /src/public /usr/share/nginx/html

# Restore the unprivileged runtime user
USER 101

# Fail the build on a broken config instead of at the first rollout. nginx -t
# leaves its pid file and temp dirs in /tmp; remove them so /tmp starts empty
# for whichever user runs the container (the cluster runs it as 10001).
RUN nginx -t && find /tmp -mindepth 1 -delete

# Expose port 8080 (unprivileged port)
EXPOSE 8080

# Run Nginx in foreground
CMD ["nginx", "-g", "daemon off;"]
