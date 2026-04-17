package main

import (
	"context"
	"log"
	"net/http"
	"os"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/config"
	"github.com/aws/aws-sdk-go-v2/credentials"
	"github.com/aws/aws-sdk-go-v2/service/dynamodb"
	"github.com/gin-gonic/gin"
	"github.com/redis/go-redis/v9"
)

type Server struct {
	router       *gin.Engine
	rdb          *redis.Client
	ddb          DynamoDBAPI
	tableName    string
	cacheEnabled bool
}

func main() {
	rdb := redis.NewClient(&redis.Options{
		Addr:     getEnv("REDIS_ADDR", "localhost:6379"),
		Password: getEnv("REDIS_PASSWORD", ""),
		DB:       0,
	})

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := rdb.Ping(ctx).Err(); err != nil {
		log.Fatalf("redis connection failed: %v", err)
	}
	log.Println("connected to redis")

	ddb := newDynamoClient()

	s := &Server{
		rdb:          rdb,
		ddb:          ddb,
		tableName:    getEnv("DYNAMO_TABLE", "songs"),
		cacheEnabled: getEnv("CACHE_ENABLED", "true") == "true",
	}

	s.router = gin.Default()
	s.routes()

	port := getEnv("PORT", "8080")
	log.Printf("catalog service listening on :%s", port)
	if err := http.ListenAndServe(":"+port, s.router); err != nil {
		log.Fatalf("server error: %v", err)
	}
}

func newDynamoClient() *dynamodb.Client {
	endpoint := getEnv("DYNAMO_ENDPOINT", "")
	region := getEnv("AWS_REGION", "us-east-1")

	if endpoint != "" {
		// local DynamoDB
		cfg, err := config.LoadDefaultConfig(context.TODO(),
			config.WithRegion(region),
			config.WithCredentialsProvider(credentials.NewStaticCredentialsProvider("dummy", "dummy", "")),
			config.WithEndpointResolverWithOptions(
				aws.EndpointResolverWithOptionsFunc(func(service, reg string, opts ...interface{}) (aws.Endpoint, error) {
					return aws.Endpoint{URL: endpoint}, nil
				}),
			),
		)
		if err != nil {
			log.Fatalf("dynamo config error: %v", err)
		}
		return dynamodb.NewFromConfig(cfg)
	}

	// AWS
	cfg, err := config.LoadDefaultConfig(context.TODO(), config.WithRegion(region))
	if err != nil {
		log.Fatalf("dynamo config error: %v", err)
	}
	return dynamodb.NewFromConfig(cfg)
}

func (s *Server) routes() {
	s.router.GET("/health", s.health)
	s.router.POST("/songs", s.createSong)
	s.router.GET("/songs/:id", s.getSong)
	s.router.PUT("/songs/:id", s.updateSong)
}

func (s *Server) health(c *gin.Context) {
	c.JSON(http.StatusOK, gin.H{"status": "ok", "service": "catalog"})
}

func getEnv(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}
