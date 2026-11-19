FROM --platform=$BUILDPLATFORM harbor.rcrumana.xyz/proxy-dockerhub/library/composer:2@sha256:919efe8e62179c71dfd31fad035fd671fe7454211c6b2aa30a10af0ab4acedba AS build
ARG PROVIDER_REVISION=e246e454262dc83f9260c703d2daf63d75932bc9
ARG PROVIDER_SHA256=5fbf833ea0bc90cd4a78cee62c23da66bd5e490a04076462d472e79c974be529
WORKDIR /src
COPY provider.patch /provider.patch
RUN curl -fsSL "https://codeload.github.com/madbob/fulltextsearch_opensearch/tar.gz/${PROVIDER_REVISION}" -o /tmp/source.tgz \
    && echo "${PROVIDER_SHA256}  /tmp/source.tgz" | sha256sum -c - \
    && tar xzf /tmp/source.tgz --strip-components=1 \
    && git apply /provider.patch \
    && composer install --no-dev --prefer-dist --no-interaction --no-scripts --no-plugins \
    && mkdir /provider \
    && cp -R appinfo img lib vendor LICENSE /provider/ \
    && rm /provider/appinfo/routes.php
FROM harbor.rcrumana.xyz/mirror/library/alpine:3.24.4@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf
COPY --from=build /provider /provider
ENTRYPOINT ["cp", "-R", "/provider/.", "/install/"]
