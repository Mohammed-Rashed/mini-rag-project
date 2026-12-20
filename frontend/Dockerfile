# MR-33: static dashboard/widget host. Build the bundle first (`npm ci && npm run build`);
# the image only copies dist/ so it needs no Node toolchain.
FROM nginx:alpine@sha256:65645c7bb6a0661892a8b03b89d0743208a18dd2f3f17a54ef4b76fb8e2f2a10
COPY deploy/nginx.conf /etc/nginx/nginx.conf
COPY deploy/snippets/ /etc/nginx/snippets/
COPY dist/ /usr/share/nginx/html/
RUN rm -f /etc/nginx/conf.d/default.conf && test -f /usr/share/nginx/html/index.html \
    && test -f /usr/share/nginx/html/embed.html && test -f /usr/share/nginx/html/widget/v1/widget.js
USER 101:101
EXPOSE 8080
# Skip the image's entrypoint scripts: they rewrite config, which is read-only here.
ENTRYPOINT ["nginx", "-g", "daemon off;"]
