ARG NEXTCLOUD_IMAGE=harbor.rcrumana.xyz/mirror/library/nextcloud:35.0.3-apache@sha256:f22d1dd63844bd15bbf6c2019149653c3d1c775ba48b173b56c3c6ad5f386196

FROM --platform=$BUILDPLATFORM harbor.rcrumana.xyz/mirror/library/alpine:3.24.4@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf AS user-oidc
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
