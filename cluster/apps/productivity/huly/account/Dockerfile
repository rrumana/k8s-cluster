FROM harbor.rcrumana.xyz/proxy-dockerhub/hardcoreeng/account:v0.7.426@sha256:a77b42617b7c88e886458966c0001952c22f882feb44f78e9f6f8d89d7e73c1c AS adapter
COPY patch-bundle.cjs /tmp/huly-patch.cjs
RUN node /tmp/huly-patch.cjs /usr/src/app/bundle.js && node --check /usr/src/app/bundle.js

FROM harbor.rcrumana.xyz/proxy-dockerhub/hardcoreeng/account:v0.7.426@sha256:a77b42617b7c88e886458966c0001952c22f882feb44f78e9f6f8d89d7e73c1c
COPY --from=adapter /usr/src/app/bundle.js /usr/src/app/bundle.js
