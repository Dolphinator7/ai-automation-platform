FROM node:20-alpine AS base
WORKDIR /app

COPY package*.json ./
RUN npm install

COPY . .
ARG NEXT_PUBLIC_API_BASE_URL
ARG NEXT_PUBLIC_AUTH_MODE
ARG NEXT_PUBLIC_APP_ENV
ARG NEXT_PUBLIC_TENANT_ID
ENV NEXT_PUBLIC_API_BASE_URL=${NEXT_PUBLIC_API_BASE_URL} \
    NEXT_PUBLIC_AUTH_MODE=${NEXT_PUBLIC_AUTH_MODE} \
    NEXT_PUBLIC_APP_ENV=${NEXT_PUBLIC_APP_ENV} \
    NEXT_PUBLIC_TENANT_ID=${NEXT_PUBLIC_TENANT_ID}
RUN if [ "$NEXT_PUBLIC_APP_ENV" = "production" ] && [ "${NEXT_PUBLIC_API_BASE_URL#https://}" = "$NEXT_PUBLIC_API_BASE_URL" ]; then \
      echo "Production NEXT_PUBLIC_API_BASE_URL must use HTTPS." >&2; exit 1; \
    fi
RUN npm run build

FROM node:20-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production

COPY --from=base --chown=node:node /app/.next ./.next
COPY --from=base --chown=node:node /app/public ./public
COPY --from=base --chown=node:node /app/package.json ./package.json
COPY --from=base --chown=node:node /app/node_modules ./node_modules

EXPOSE 3000
USER node
CMD ["npm", "run", "start"]
