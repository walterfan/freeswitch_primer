FROM node:24.11.0-alpine AS dependencies
WORKDIR /phone
RUN npm install --ignore-scripts --no-audit --no-fund --save-exact sip.js@0.21.2 zod@3.25.76

FROM nginx:1.28.0-alpine
COPY --from=dependencies /phone/node_modules/sip.js/lib /usr/share/nginx/html/vendor/sip.js
COPY --from=dependencies /phone/node_modules/zod/v3 /usr/share/nginx/html/vendor/zod
COPY index.html phone.js /usr/share/nginx/html/
