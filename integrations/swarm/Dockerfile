FROM node:22-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends git python3 ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/swarm
COPY package.json package-lock.json tsconfig.json ./
COPY src ./src
RUN npm ci && npm run build && npm prune --omit=dev
COPY hive-runner.mjs ./
USER node
WORKDIR /work/repository
ENTRYPOINT ["node", "/opt/swarm/hive-runner.mjs"]
