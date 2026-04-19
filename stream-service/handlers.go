package main

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"net/http"
	"strconv"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/dynamodb"
	"github.com/aws/aws-sdk-go-v2/service/dynamodb/types"
	"github.com/aws/aws-sdk-go-v2/service/sqs"
	"github.com/gin-gonic/gin"
)

type PlayEvent struct {
	SongID  string `json:"song_id"`
	UserID  string `json:"user_id"`
	EventID string `json:"event_id,omitempty"`
}

func newEventID() string {
	b := make([]byte, 16)
	rand.Read(b)
	return hex.EncodeToString(b)
}

// POST /play - enqueue to SQS (Experiment 1b)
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

	evt.EventID = newEventID()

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

// POST /play-direct - naive direct write to DynamoDB (Experiment 1a)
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

	if err := incrementPlayCountNaive(context.Background(), s.ddb, s.tableName, evt.SongID); err != nil {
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

// incrementPlayCount uses DynamoDB atomic ADD - safe under concurrency.
// Used by the SQS consumer path.
func incrementPlayCount(ctx context.Context, ddb DynamoDBAPI, table, songID string) error {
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

// incrementPlayCountIdempotent atomically increments the play count only if
// the event_id has not been seen before. It does this in two steps:
//  1. PutItem to the processed_events table with condition attribute_not_exists.
//     If the event was already processed, this fails with ConditionalCheckFailed
//     and we skip the increment.
//  2. If step 1 succeeds, run the atomic ADD on the play_counts table.
//
// This eliminates the overcounting caused by SQS at-least-once redelivery.
func incrementPlayCountIdempotent(ctx context.Context, ddb DynamoDBAPI, table, dedupTable, songID, eventID string) error {
	// Step 1: try to claim this event_id
	ttl := time.Now().Add(24 * time.Hour).Unix()
	_, err := ddb.PutItem(ctx, &dynamodb.PutItemInput{
		TableName: aws.String(dedupTable),
		Item: map[string]types.AttributeValue{
			"event_id": &types.AttributeValueMemberS{Value: eventID},
			"song_id":  &types.AttributeValueMemberS{Value: songID},
			"ttl":      &types.AttributeValueMemberN{Value: strconv.FormatInt(ttl, 10)},
		},
		ConditionExpression: aws.String("attribute_not_exists(event_id)"),
	})
	if err != nil {
		var condErr *types.ConditionalCheckFailedException
		if errors.As(err, &condErr) {
			// duplicate - already processed, skip silently
			log.Printf("dedupe: skipping duplicate event %s for song %s", eventID, songID)
			return nil
		}
		return fmt.Errorf("dedupe put failed: %w", err)
	}

	// Step 2: event is new, do the atomic increment
	return incrementPlayCount(ctx, ddb, table, songID)
}

// incrementPlayCountNaive performs a read-modify-write WITHOUT any concurrency
// control. This is intentionally racy: two concurrent requests can both read
// the same count, both compute count+1, and both write the same value back,
// silently losing one increment. Used by the /play-direct path so Experiment 1
// can demonstrate why the SQS-buffered pipeline exists.
func incrementPlayCountNaive(ctx context.Context, ddb DynamoDBAPI, table, songID string) error {
	out, err := ddb.GetItem(ctx, &dynamodb.GetItemInput{
		TableName: aws.String(table),
		Key: map[string]types.AttributeValue{
			"song_id": &types.AttributeValueMemberS{Value: songID},
		},
	})
	if err != nil {
		return err
	}

	var count int64
	if out.Item != nil {
		if v, ok := out.Item["play_count"].(*types.AttributeValueMemberN); ok {
			_ = json.Unmarshal([]byte(v.Value), &count)
		}
	}
	count++

	_, err = ddb.PutItem(ctx, &dynamodb.PutItemInput{
		TableName: aws.String(table),
		Item: map[string]types.AttributeValue{
			"song_id":    &types.AttributeValueMemberS{Value: songID},
			"play_count": &types.AttributeValueMemberN{Value: fmt.Sprintf("%d", count)},
		},
	})
	return err
}
