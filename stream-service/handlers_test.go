package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/dynamodb"
	dbtypes "github.com/aws/aws-sdk-go-v2/service/dynamodb/types"
	"github.com/aws/aws-sdk-go-v2/service/sqs"
	sqstypes "github.com/aws/aws-sdk-go-v2/service/sqs/types"
	"github.com/gin-gonic/gin"
)

// --- Mock DynamoDB ---

type mockDynamoDB struct {
	playCounts      map[string]int64    // song_id -> count
	processedEvents map[string]bool     // event_id -> true (dedupe tracking)
	getErr          error
	updateErr       error
	putErr          error
}

func newMockDynamoDB() *mockDynamoDB {
	return &mockDynamoDB{
		playCounts:      make(map[string]int64),
		processedEvents: make(map[string]bool),
	}
}

func (m *mockDynamoDB) GetItem(_ context.Context, input *dynamodb.GetItemInput, _ ...func(*dynamodb.Options)) (*dynamodb.GetItemOutput, error) {
	if m.getErr != nil {
		return nil, m.getErr
	}
	songID := input.Key["song_id"].(*dbtypes.AttributeValueMemberS).Value
	count, ok := m.playCounts[songID]
	if !ok {
		return &dynamodb.GetItemOutput{Item: nil}, nil
	}
	return &dynamodb.GetItemOutput{
		Item: map[string]dbtypes.AttributeValue{
			"song_id":    &dbtypes.AttributeValueMemberS{Value: songID},
			"play_count": &dbtypes.AttributeValueMemberN{Value: fmt.Sprintf("%d", count)},
		},
	}, nil
}

func (m *mockDynamoDB) UpdateItem(_ context.Context, input *dynamodb.UpdateItemInput, _ ...func(*dynamodb.Options)) (*dynamodb.UpdateItemOutput, error) {
	if m.updateErr != nil {
		return nil, m.updateErr
	}
	songID := input.Key["song_id"].(*dbtypes.AttributeValueMemberS).Value
	m.playCounts[songID]++
	return &dynamodb.UpdateItemOutput{}, nil
}

func (m *mockDynamoDB) PutItem(_ context.Context, input *dynamodb.PutItemInput, _ ...func(*dynamodb.Options)) (*dynamodb.PutItemOutput, error) {
	if m.putErr != nil {
		return nil, m.putErr
	}

	// Dedupe table: has event_id key + conditional expression
	if input.ConditionExpression != nil && *input.ConditionExpression == "attribute_not_exists(event_id)" {
		eventID := input.Item["event_id"].(*dbtypes.AttributeValueMemberS).Value
		if m.processedEvents[eventID] {
			return nil, &dbtypes.ConditionalCheckFailedException{
				Message: aws.String("The conditional request failed"),
			}
		}
		m.processedEvents[eventID] = true
		return &dynamodb.PutItemOutput{}, nil
	}

	// Play counts table: naive RMW PutItem (no condition)
	songID := input.Item["song_id"].(*dbtypes.AttributeValueMemberS).Value
	countStr := input.Item["play_count"].(*dbtypes.AttributeValueMemberN).Value
	var count int64
	fmt.Sscanf(countStr, "%d", &count)
	m.playCounts[songID] = count
	return &dynamodb.PutItemOutput{}, nil
}

// --- Mock SQS ---

type mockSQS struct {
	messages []sqstypes.Message
	sendErr  error
}

func newMockSQS() *mockSQS {
	return &mockSQS{}
}

func (m *mockSQS) SendMessage(_ context.Context, input *sqs.SendMessageInput, _ ...func(*sqs.Options)) (*sqs.SendMessageOutput, error) {
	if m.sendErr != nil {
		return nil, m.sendErr
	}
	m.messages = append(m.messages, sqstypes.Message{
		Body:      input.MessageBody,
		MessageId: aws.String(fmt.Sprintf("msg-%d", len(m.messages))),
	})
	return &sqs.SendMessageOutput{MessageId: aws.String(fmt.Sprintf("msg-%d", len(m.messages)-1))}, nil
}

func (m *mockSQS) ReceiveMessage(_ context.Context, _ *sqs.ReceiveMessageInput, _ ...func(*sqs.Options)) (*sqs.ReceiveMessageOutput, error) {
	return &sqs.ReceiveMessageOutput{Messages: nil}, nil
}

func (m *mockSQS) DeleteMessage(_ context.Context, _ *sqs.DeleteMessageInput, _ ...func(*sqs.Options)) (*sqs.DeleteMessageOutput, error) {
	return &sqs.DeleteMessageOutput{}, nil
}

// --- Test helpers ---

func setupTestServer(t *testing.T) (*Server, *mockDynamoDB, *mockSQS) {
	t.Helper()
	gin.SetMode(gin.TestMode)

	mockDB := newMockDynamoDB()
	mockQueue := newMockSQS()

	s := &Server{
		ddb:            mockDB,
		sqs:            mockQueue,
		queueURL:       "https://sqs.us-east-1.amazonaws.com/123456789/test-queue",
		tableName:      "play_counts",
		dedupTableName: "processed_events",
	}
	s.router = gin.New()
	s.routes()

	return s, mockDB, mockQueue
}

func doRequest(s *Server, method, path, body string) *httptest.ResponseRecorder {
	var req *http.Request
	if body != "" {
		req = httptest.NewRequest(method, path, strings.NewReader(body))
		req.Header.Set("Content-Type", "application/json")
	} else {
		req = httptest.NewRequest(method, path, nil)
	}
	w := httptest.NewRecorder()
	s.router.ServeHTTP(w, req)
	return w
}

func parseBody(t *testing.T, w *httptest.ResponseRecorder) map[string]interface{} {
	t.Helper()
	var result map[string]interface{}
	if err := json.Unmarshal(w.Body.Bytes(), &result); err != nil {
		t.Fatalf("failed to parse response body: %v", err)
	}
	return result
}

// --- Tests ---

func TestHealth(t *testing.T) {
	s, _, _ := setupTestServer(t)

	w := doRequest(s, "GET", "/health", "")

	if w.Code != http.StatusOK {
		t.Errorf("expected 200, got %d", w.Code)
	}
	body := parseBody(t, w)
	if body["service"] != "stream" {
		t.Errorf("expected service=stream, got %v", body["service"])
	}
}

func TestEnqueuePlay(t *testing.T) {
	s, _, mockQueue := setupTestServer(t)

	w := doRequest(s, "POST", "/play", `{"song_id":"song1","user_id":"user1"}`)

	if w.Code != http.StatusAccepted {
		t.Errorf("expected 202, got %d", w.Code)
	}
	body := parseBody(t, w)
	if body["status"] != "queued" {
		t.Errorf("expected status=queued, got %v", body["status"])
	}
	if len(mockQueue.messages) != 1 {
		t.Errorf("expected 1 message in queue, got %d", len(mockQueue.messages))
	}

	// verify message content
	var evt PlayEvent
	json.Unmarshal([]byte(*mockQueue.messages[0].Body), &evt)
	if evt.SongID != "song1" {
		t.Errorf("expected song_id=song1 in message, got %s", evt.SongID)
	}
	if evt.EventID == "" {
		t.Error("expected event_id to be set, got empty string")
	}
}

func TestEnqueuePlayMissingSongID(t *testing.T) {
	s, _, _ := setupTestServer(t)

	w := doRequest(s, "POST", "/play", `{"user_id":"user1"}`)

	if w.Code != http.StatusBadRequest {
		t.Errorf("expected 400, got %d", w.Code)
	}
}

func TestEnqueuePlayInvalidBody(t *testing.T) {
	s, _, _ := setupTestServer(t)

	w := doRequest(s, "POST", "/play", "not json")

	if w.Code != http.StatusBadRequest {
		t.Errorf("expected 400, got %d", w.Code)
	}
}

func TestEnqueuePlaySQSError(t *testing.T) {
	s, _, mockQueue := setupTestServer(t)
	mockQueue.sendErr = fmt.Errorf("simulated SQS failure")

	w := doRequest(s, "POST", "/play", `{"song_id":"song1","user_id":"user1"}`)

	if w.Code != http.StatusInternalServerError {
		t.Errorf("expected 500, got %d", w.Code)
	}
}

func TestDirectPlay(t *testing.T) {
	s, mockDB, _ := setupTestServer(t)

	w := doRequest(s, "POST", "/play-direct", `{"song_id":"song1","user_id":"user1"}`)

	if w.Code != http.StatusOK {
		t.Errorf("expected 200, got %d", w.Code)
	}
	if mockDB.playCounts["song1"] != 1 {
		t.Errorf("expected play_count=1, got %d", mockDB.playCounts["song1"])
	}
}

func TestDirectPlayMultiple(t *testing.T) {
	s, mockDB, _ := setupTestServer(t)

	for i := 0; i < 5; i++ {
		w := doRequest(s, "POST", "/play-direct", `{"song_id":"song1","user_id":"user1"}`)
		if w.Code != http.StatusOK {
			t.Errorf("request %d: expected 200, got %d", i, w.Code)
		}
	}

	if mockDB.playCounts["song1"] != 5 {
		t.Errorf("expected play_count=5, got %d", mockDB.playCounts["song1"])
	}
}

func TestDirectPlayMissingSongID(t *testing.T) {
	s, _, _ := setupTestServer(t)

	w := doRequest(s, "POST", "/play-direct", `{"user_id":"user1"}`)

	if w.Code != http.StatusBadRequest {
		t.Errorf("expected 400, got %d", w.Code)
	}
}

func TestDirectPlayDynamoError(t *testing.T) {
	s, mockDB, _ := setupTestServer(t)
	mockDB.putErr = fmt.Errorf("simulated dynamo failure")

	w := doRequest(s, "POST", "/play-direct", `{"song_id":"song1","user_id":"user1"}`)

	if w.Code != http.StatusInternalServerError {
		t.Errorf("expected 500, got %d", w.Code)
	}
}

func TestGetPlayCount(t *testing.T) {
	s, mockDB, _ := setupTestServer(t)
	mockDB.playCounts["song1"] = 42

	w := doRequest(s, "GET", "/play-count/song1", "")

	if w.Code != http.StatusOK {
		t.Errorf("expected 200, got %d", w.Code)
	}
	body := parseBody(t, w)
	if body["song_id"] != "song1" {
		t.Errorf("expected song_id=song1, got %v", body["song_id"])
	}
	if int64(body["play_count"].(float64)) != 42 {
		t.Errorf("expected play_count=42, got %v", body["play_count"])
	}
}

func TestGetPlayCountZero(t *testing.T) {
	s, _, _ := setupTestServer(t)

	w := doRequest(s, "GET", "/play-count/nonexistent", "")

	if w.Code != http.StatusOK {
		t.Errorf("expected 200, got %d", w.Code)
	}
	body := parseBody(t, w)
	if int64(body["play_count"].(float64)) != 0 {
		t.Errorf("expected play_count=0, got %v", body["play_count"])
	}
}

func TestGetPlayCountDynamoError(t *testing.T) {
	s, mockDB, _ := setupTestServer(t)
	mockDB.getErr = fmt.Errorf("simulated dynamo failure")

	w := doRequest(s, "GET", "/play-count/song1", "")

	if w.Code != http.StatusInternalServerError {
		t.Errorf("expected 500, got %d", w.Code)
	}
}

func TestHandleMessage(t *testing.T) {
	s, mockDB, _ := setupTestServer(t)

	msg := sqstypes.Message{
		Body:      aws.String(`{"song_id":"song1","user_id":"user1","event_id":"evt-001"}`),
		MessageId: aws.String("test-msg-1"),
	}

	err := s.handleMessage(msg)
	if err != nil {
		t.Errorf("expected no error, got %v", err)
	}
	if mockDB.playCounts["song1"] != 1 {
		t.Errorf("expected play_count=1, got %d", mockDB.playCounts["song1"])
	}
}

func TestHandleMessageDuplicate(t *testing.T) {
	s, mockDB, _ := setupTestServer(t)

	msg := sqstypes.Message{
		Body:      aws.String(`{"song_id":"song1","user_id":"user1","event_id":"evt-dup"}`),
		MessageId: aws.String("test-msg-dup"),
	}

	// First delivery - should increment
	err := s.handleMessage(msg)
	if err != nil {
		t.Errorf("first delivery: expected no error, got %v", err)
	}
	if mockDB.playCounts["song1"] != 1 {
		t.Errorf("first delivery: expected play_count=1, got %d", mockDB.playCounts["song1"])
	}

	// Second delivery (redelivery) - should be skipped
	err = s.handleMessage(msg)
	if err != nil {
		t.Errorf("redelivery: expected no error, got %v", err)
	}
	if mockDB.playCounts["song1"] != 1 {
		t.Errorf("redelivery: expected play_count to stay at 1, got %d", mockDB.playCounts["song1"])
	}
}

func TestHandleMessageWithoutEventID(t *testing.T) {
	s, mockDB, _ := setupTestServer(t)

	// Old-format message without event_id - should fall back to non-idempotent path
	msg := sqstypes.Message{
		Body:      aws.String(`{"song_id":"song1","user_id":"user1"}`),
		MessageId: aws.String("test-msg-old"),
	}

	err := s.handleMessage(msg)
	if err != nil {
		t.Errorf("expected no error, got %v", err)
	}
	if mockDB.playCounts["song1"] != 1 {
		t.Errorf("expected play_count=1, got %d", mockDB.playCounts["song1"])
	}
}

func TestHandleMessageMalformedJSON(t *testing.T) {
	s, mockDB, _ := setupTestServer(t)

	msg := sqstypes.Message{
		Body:      aws.String("not json"),
		MessageId: aws.String("test-msg-bad"),
	}

	err := s.handleMessage(msg)
	if err != nil {
		t.Errorf("expected nil error for malformed message (discard), got %v", err)
	}
	if len(mockDB.playCounts) != 0 {
		t.Errorf("expected no play counts for malformed message")
	}
}
