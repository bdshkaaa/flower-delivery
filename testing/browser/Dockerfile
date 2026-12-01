FROM mcr.microsoft.com/playwright:v1.61.1-noble
WORKDIR /tests
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY catalog.spec.js playwright.config.js ./
USER pwuser
CMD ["./node_modules/.bin/playwright", "test"]
