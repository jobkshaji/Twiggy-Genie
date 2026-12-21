FROM node:24-alpine

WORKDIR /app
ENV NODE_ENV=production

COPY package*.json ./
RUN npm ci

COPY tsconfig.json ./
COPY src ./src
COPY scripts ./scripts
COPY tests ./tests
COPY public ./public
COPY data ./data

RUN npm run build && npm prune --omit=dev

ENV PORT=8787
ENV HOST=0.0.0.0
ENV DATA_DIR=/app/data
EXPOSE 8787

CMD ["node", "dist/src/server.js"]
