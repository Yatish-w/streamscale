FROM golang:1.24-alpine AS builder
WORKDIR /app
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 GOOS=linux go build -o stream-service .

FROM alpine:3.19
WORKDIR /app
COPY --from=builder /app/stream-service .
EXPOSE 8081
CMD ["./stream-service"]