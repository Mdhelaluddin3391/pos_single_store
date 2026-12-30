FROM node:20-alpine

WORKDIR /app

COPY package*.json ./
RUN npm install

COPY . .

EXPOSE 10000

ENV HOST=0.0.0.0
ENV CI=1
ENV EXPO_NO_TELEMETRY=1

CMD ["npx", "expo", "start", "--web", "--port", "10000"]
