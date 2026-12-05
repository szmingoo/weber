FROM node:24-bookworm-slim

ARG NPM_REGISTRY=https://registry.npmjs.org/
RUN npm install -g @deepseek-ai/dsh --registry=${NPM_REGISTRY} \
    --allow-scripts=@deepseek-ai/dsh-subprocess-local,koffi,node-pty,@google/genai,protobufjs

WORKDIR /opt/harness
COPY platform-theme.js cordis.yml entrypoint.mjs ./
COPY workspace ./workspace-seed

ENV DSH_HOME=/data/home
EXPOSE 3080

ENTRYPOINT ["node", "/opt/harness/entrypoint.mjs"]
