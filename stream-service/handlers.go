package main

import (
	"context"
	"encoding/json"
	"log"
	"net/http"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/dynamodb"
	"github.com/aws/aws-sdk-go-v2/service/dynamodb/types"
	"github.com/aws/aws-sdk-go-v2/service/sqs"
	"github.com/gin-gonic/gin"
)

type PlayEvent struct {
	SongID string `json:"song_id"`
	UserID string `json:"user_id"`
}

// POST /play — enqueue to SQS (Experiment 1b)
func (s *Server) enqueuePlay(c *gin.Context) {
	var evt PlayEvent
	if err := c.ShouldBindJSON(&evt); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": err.Error()})
		return
	}
	if evt.SongID == "" {
		c.JSON(http.StatusBadRequest, gin.H{"error": "song_id is required"})
		return
	}

	body, err := json.Marshal(evt)
	if err != nil {
		c.JSON(http.StatusInternalServerError, gin.H{"error": "marshal error"})
		return
	}

	ctx := context.Background()
	_, err = s.sqs.SendMessage(ctx, &sqs.SendMessageInput{
		QueueUrl:    aws.String(s.queueURL),
		MessageBody: aws.String(string(body)),
	})
	if err != nil {
		log.Printf("sqs send error: %v", err)
		c.JSON(http.StatusInternalServerError, gin.H{"error": "queue send failed"})
		return
	}

	c.JSON(http.StatusAccepted, gin.H{"status": "queued"})
}

// POST /play-direct — naive direct write to DynamoDB (Experiment 1a)
// This is the baseline that will show data loss under concurrency.
func (s *Server) directPlay(c *gin.Context) {
	var evt PlayEvent
	if err := c.ShouldBindJSON(&evt); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": err.Error()})
		return
	}
	if evt.SongID == "" {
		c.JSON(http.StatusBadRequest, gin.H{"error": "song_id is required"})
		return
	}

	if err := incrementPlayCount(context.Background(), s.ddb, s.tableName, evt.SongID); err != nil {
		log.Printf("direct write error: %v", err)
		c.JSON(http.StatusInternalServerError, gin.H{"error": "write failed"})
		return
	}

	c.JSON(http.StatusOK, gin.H{"status": "written"})
}

// GET /play-count/:id
func (s *Server) getPlayCount(c *gin.Context) {
	id := c.Param("id")
	ctx := context.Background()

	result, err := s.ddb.GetItem(ctx, &dynamodb.GetItemInput{
		TableName: aws.String(s.tableName),
		Key: map[string]types.AttributeValue{
			"song_id": &types.AttributeValueMemberS{Value: id},
		},
	})
	if err != nil {
		log.Printf("dynamo get error: %v", err)
		c.JSON(http.StatusInternalServerError, gin.H{"error": "db read failed"})
		return
	}
	if result.Item == nil {
		c.JSON(http.StatusOK, gin.H{"song_id": id, "play_count": 0})
		return
	}

	var count int64
	if v, ok := result.Item["play_count"].(*types.AttributeValueMemberN); ok {
		json.Unmarshal([]byte(v.Value), &count)
	}

	c.JSON(http.StatusOK, gin.H{"song_id": id, "play_count": count})
}

// incrementPlayCount uses DynamoDB atomic ADD — safe under concurrency
func incrementPlayCount(ctx context.Context, ddb *dynamodb.Client, table, songID string) error {
	_, err := ddb.UpdateItem(ctx, &dynamodb.UpdateItemInput{
		TableName: aws.String(table),
		Key: map[string]types.AttributeValue{
			"song_id": &types.AttributeValueMemberS{Value: songID},
		},
		UpdateExpression: aws.String("ADD play_count :inc"),
		ExpressionAttributeValues: map[string]types.AttributeValue{
			":inc": &types.AttributeValueMemberN{Value: "1"},
		},
	})
	return err
}
