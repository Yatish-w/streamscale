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
	"github.com/aws/aws-sdk-go-v2/service/sqs"
	"github.com/gin-gonic/gin"
)

type Server struct {
	router         *gin.Engine
	ddb            DynamoDBAPI
	sqs            SQSAPI
	queueURL       string
	tableName      string
	dedupTableName string
}

func main() {
	ddb, sqsClient := newClients()

	s := &Server{
		ddb:            ddb,
		sqs:            sqsClient,
		queueURL:       getEnv("SQS_QUEUE_URL", ""),
		tableName:      getEnv("DYNAMO_TABLE", "play_counts"),
		dedupTableName: getEnv("DEDUP_TABLE", "processed_events"),
	}

	if s.queueURL == "" {
		log.Fatal("SQS_QUEUE_URL is required")
	}

	// start SQS consumer in background
	go s.startConsumer()

	s.router = gin.Default()
	s.routes()

	port := getEnv("PORT", "8081")
	log.Printf("stream service listening on :%s", port)
	if err := http.ListenAndServe(":"+port, s.router); err != nil {
		log.Fatalf("server error: %v", err)
	}
}

func newClients() (*dynamodb.Client, *sqs.Client) {
	endpoint := getEnv("DYNAMO_ENDPOINT", "")
	sqsEndpoint := getEnv("SQS_ENDPOINT", "")
	region := getEnv("AWS_REGION", "us-east-1")

	if endpoint != "" {
		// local mode
		cfg, err := config.LoadDefaultConfig(context.TODO(),
			config.WithRegion(region),
			config.WithCredentialsProvider(credentials.NewStaticCredentialsProvider("dummy", "dummy", "")),
			config.WithEndpointResolverWithOptions(
				aws.EndpointResolverWithOptionsFunc(func(service, reg string, opts ...interface{}) (aws.Endpoint, error) {
					switch service {
					case dynamodb.ServiceID:
						return aws.Endpoint{URL: endpoint}, nil
					case sqs.ServiceID:
						return aws.Endpoint{URL: sqsEndpoint}, nil
					}
					return aws.Endpoint{}, &aws.EndpointNotFoundError{}
				}),
			),
		)
		if err != nil {
			log.Fatalf("aws config error: %v", err)
		}
		return dynamodb.NewFromConfig(cfg), sqs.NewFromConfig(cfg)
	}

	// AWS
	cfg, err := config.LoadDefaultConfig(context.TODO(),
		config.WithRegion(region),
		config.WithRetryMaxAttempts(3),
	)
	if err != nil {
		log.Fatalf("aws config error: %v", err)
	}
	return dynamodb.NewFromConfig(cfg), sqs.NewFromConfig(cfg)
}

func (s *Server) routes() {
	s.router.GET("/health", s.health)

	// SQS-buffered path (Experiment 1b)
	s.router.POST("/play", s.enqueuePlay)

	// naive direct-write path (Experiment 1a - for comparison only)
	s.router.POST("/play-direct", s.directPlay)

	// read play count
	s.router.GET("/play-count/:id", s.getPlayCount)
}

func (s *Server) health(c *gin.Context) {
	c.JSON(http.StatusOK, gin.H{"status": "ok", "service": "stream"})
}

func getEnv(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}

func mustParseDuration(s string, fallback time.Duration) time.Duration {
	d, err := time.ParseDuration(s)
	if err != nil {
		return fallback
	}
	return d
}
