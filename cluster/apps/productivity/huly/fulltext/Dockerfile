FROM harbor.rcrumana.xyz/proxy-dockerhub/hardcoreeng/fulltext:v0.7.426@sha256:e8670c41aab79b0e4e15230aad61e2e7e886e57cc83796e92ecb3c4d1f99209a AS adapter
WORKDIR /opt/huly-search
COPY package.json package-lock.json patch-bundle.cjs ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund \
    && node patch-bundle.cjs /usr/src/app/bundle.js \
    && node --check /usr/src/app/bundle.js

FROM harbor.rcrumana.xyz/proxy-dockerhub/hardcoreeng/fulltext:v0.7.426@sha256:e8670c41aab79b0e4e15230aad61e2e7e886e57cc83796e92ecb3c4d1f99209a
COPY --from=adapter /opt/huly-search/node_modules /opt/huly-search/node_modules
COPY --from=adapter /usr/src/app/bundle.js /usr/src/app/bundle.js
ENV NODE_PATH=/opt/huly-search/node_modules
