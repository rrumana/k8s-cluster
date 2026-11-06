ARG NEXTCLOUD_IMAGE=harbor.rcrumana.xyz/mirror/library/nextcloud:33.0.10-apache@sha256:1a18e5248b836a2f925ce553bd28d7dd69b0205632372f4c506356342182be8e

FROM --platform=$BUILDPLATFORM harbor.rcrumana.xyz/mirror/library/alpine:3.24.4@sha256:93b41ef40b1677fce8fcc64ff4af09daddfacf5040afde618bc46c1e2d1cc7d4 AS user-oidc
ARG USER_OIDC_VERSION=8.13.0
ARG USER_OIDC_SHA256=6f13fa0477144a6812d8648626c64cee91807d1d0b60ca41424543086b9e2775
RUN apk add --no-cache ca-certificates curl \
    && curl --fail --location --show-error \
      "https://github.com/nextcloud-releases/user_oidc/releases/download/v${USER_OIDC_VERSION}/user_oidc-v${USER_OIDC_VERSION}.tar.gz" \
      --output /tmp/user_oidc.tar.gz \
    && echo "${USER_OIDC_SHA256}  /tmp/user_oidc.tar.gz" | sha256sum -c \
    && mkdir -p /out \
    && tar --extract --gzip --file /tmp/user_oidc.tar.gz --directory /out

FROM ${NEXTCLOUD_IMAGE}
COPY --from=user-oidc --chown=www-data:www-data \
  /out/user_oidc /usr/src/nextcloud/custom_apps/user_oidc
