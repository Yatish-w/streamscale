package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"net/http"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/feature/dynamodb/attributevalue"
	"github.com/aws/aws-sdk-go-v2/service/dynamodb"
	"github.com/aws/aws-sdk-go-v2/service/dynamodb/types"
	"github.com/gin-gonic/gin"
	"github.com/redis/go-redis/v9"
)

const cacheTTL = 60 * time.Second

type Song struct {
	ID     string `json:"id" dynamodbav:"id"`
	Title  string `json:"title" dynamodbav:"title"`
	Artist string `json:"artist" dynamodbav:"artist"`
	Album  string `json:"album" dynamodbav:"album"`
	Genre  string `json:"genre" dynamodbav:"genre"`
}

func cacheKey(id string) string {
	return fmt.Sprintf("song:%s", id)
}

// POST /songs
func (s *Server) createSong(c *gin.Context) {
	var song Song
	if err := c.ShouldBindJSON(&song); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": err.Error()})
		return
	}
	if song.ID == "" {
		c.JSON(http.StatusBadRequest, gin.H{"error": "id is required"})
		return
	}

	item, err := attributevalue.MarshalMap(song)
	if err != nil {
		c.JSON(http.StatusInternalServerError, gin.H{"error": "marshal error"})
		return
	}

	ctx := context.Background()
	_, err = s.ddb.PutItem(ctx, &dynamodb.PutItemInput{
		TableName: aws.String(s.tableName),
		Item:      item,
	})
	if err != nil {
		log.Printf("dynamo put error: %v", err)
		c.JSON(http.StatusInternalServerError, gin.H{"error": "db write failed"})
		return
	}

	c.JSON(http.StatusCreated, song)
}

// GET /songs/:id - cache-aside pattern (bypassed when cacheEnabled=false)
func (s *Server) getSong(c *gin.Context) {
	id := c.Param("id")
	ctx := context.Background()

	if s.cacheEnabled {
		// 1. try cache
		cached, err := s.rdb.Get(ctx, cacheKey(id)).Result()
		if err == nil {
			var song Song
			if jsonErr := json.Unmarshal([]byte(cached), &song); jsonErr == nil {
				c.Header("X-Cache", "HIT")
				c.JSON(http.StatusOK, song)
				return
			}
		} else if !errors.Is(err, redis.Nil) {
			log.Printf("redis get error: %v", err)
		}
	}

	// 2. fetch from DynamoDB (cache miss, or cache disabled)
	result, err := s.ddb.GetItem(ctx, &dynamodb.GetItemInput{
		TableName: aws.String(s.tableName),
		Key: map[string]types.AttributeValue{
			"id": &types.AttributeValueMemberS{Value: id},
		},
	})
	if err != nil {
		log.Printf("dynamo get error: %v", err)
		c.JSON(http.StatusInternalServerError, gin.H{"error": "db read failed"})
		return
	}
	if result.Item == nil {
		c.JSON(http.StatusNotFound, gin.H{"error": "song not found"})
		return
	}

	var song Song
	if err := attributevalue.UnmarshalMap(result.Item, &song); err != nil {
		c.JSON(http.StatusInternalServerError, gin.H{"error": "unmarshal error"})
		return
	}

	if s.cacheEnabled {
		// 3. populate cache
		data, _ := json.Marshal(song)
		if err := s.rdb.Set(ctx, cacheKey(id), data, cacheTTL).Err(); err != nil {
			log.Printf("redis set error: %v", err)
		}
		c.Header("X-Cache", "MISS")
	} else {
		c.Header("X-Cache", "DISABLED")
	}

	c.JSON(http.StatusOK, song)
}

// PUT /songs/:id - update metadata and invalidate cache
func (s *Server) updateSong(c *gin.Context) {
	id := c.Param("id")
	var song Song
	if err := c.ShouldBindJSON(&song); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"error": err.Error()})
		return
	}
	song.ID = id

	item, err := attributevalue.MarshalMap(song)
	if err != nil {
		c.JSON(http.StatusInternalServerError, gin.H{"error": "marshal error"})
		return
	}

	ctx := context.Background()
	_, err = s.ddb.PutItem(ctx, &dynamodb.PutItemInput{
		TableName: aws.String(s.tableName),
		Item:      item,
	})
	if err != nil {
		log.Printf("dynamo put error: %v", err)
		c.JSON(http.StatusInternalServerError, gin.H{"error": "db write failed"})
		return
	}

	// invalidate cache (no-op when cache is disabled)
	if s.cacheEnabled {
		if err := s.rdb.Del(ctx, cacheKey(id)).Err(); err != nil {
			log.Printf("redis del error: %v", err)
		}
	}

	c.JSON(http.StatusOK, song)
}
