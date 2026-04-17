package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/alicebob/miniredis/v2"
	"github.com/aws/aws-sdk-go-v2/service/dynamodb"
	"github.com/aws/aws-sdk-go-v2/service/dynamodb/types"
	"github.com/gin-gonic/gin"
	"github.com/redis/go-redis/v9"
)

// --- Mock DynamoDB ---

type mockDynamoDB struct {
	items map[string]map[string]types.AttributeValue
	err   error
}

func newMockDynamoDB() *mockDynamoDB {
	return &mockDynamoDB{items: make(map[string]map[string]types.AttributeValue)}
}

func (m *mockDynamoDB) PutItem(_ context.Context, input *dynamodb.PutItemInput, _ ...func(*dynamodb.Options)) (*dynamodb.PutItemOutput, error) {
	if m.err != nil {
		return nil, m.err
	}
	table := *input.TableName
	id := input.Item["id"].(*types.AttributeValueMemberS).Value
	m.items[table+":"+id] = input.Item
	return &dynamodb.PutItemOutput{}, nil
}

func (m *mockDynamoDB) GetItem(_ context.Context, input *dynamodb.GetItemInput, _ ...func(*dynamodb.Options)) (*dynamodb.GetItemOutput, error) {
	if m.err != nil {
		return nil, m.err
	}
	table := *input.TableName
	id := input.Key["id"].(*types.AttributeValueMemberS).Value
	item, ok := m.items[table+":"+id]
	if !ok {
		return &dynamodb.GetItemOutput{Item: nil}, nil
	}
	return &dynamodb.GetItemOutput{Item: item}, nil
}

// --- Test helpers ---

func setupTestServer(t *testing.T) (*Server, *miniredis.Miniredis) {
	t.Helper()
	gin.SetMode(gin.TestMode)

	mr, err := miniredis.Run()
	if err != nil {
		t.Fatalf("failed to start miniredis: %v", err)
	}

	rdb := redis.NewClient(&redis.Options{Addr: mr.Addr()})

	s := &Server{
		rdb:          rdb,
		ddb:          newMockDynamoDB(),
		tableName:    "songs",
		cacheEnabled: true,
	}
	s.router = gin.New()
	s.routes()

	return s, mr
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
	s, mr := setupTestServer(t)
	defer mr.Close()

	w := doRequest(s, "GET", "/health", "")

	if w.Code != http.StatusOK {
		t.Errorf("expected 200, got %d", w.Code)
	}
	body := parseBody(t, w)
	if body["service"] != "catalog" {
		t.Errorf("expected service=catalog, got %v", body["service"])
	}
}

func TestCreateSong(t *testing.T) {
	s, mr := setupTestServer(t)
	defer mr.Close()

	payload := `{"id":"song1","title":"Test Song","artist":"Test Artist","album":"Test Album","genre":"Pop"}`
	w := doRequest(s, "POST", "/songs", payload)

	if w.Code != http.StatusCreated {
		t.Errorf("expected 201, got %d", w.Code)
	}
	body := parseBody(t, w)
	if body["id"] != "song1" {
		t.Errorf("expected id=song1, got %v", body["id"])
	}
	if body["title"] != "Test Song" {
		t.Errorf("expected title=Test Song, got %v", body["title"])
	}
}

func TestCreateSongMissingID(t *testing.T) {
	s, mr := setupTestServer(t)
	defer mr.Close()

	w := doRequest(s, "POST", "/songs", `{"title":"No ID Song","artist":"Artist"}`)

	if w.Code != http.StatusBadRequest {
		t.Errorf("expected 400, got %d", w.Code)
	}
}

func TestCreateSongInvalidBody(t *testing.T) {
	s, mr := setupTestServer(t)
	defer mr.Close()

	w := doRequest(s, "POST", "/songs", "not json")

	if w.Code != http.StatusBadRequest {
		t.Errorf("expected 400, got %d", w.Code)
	}
}

func TestCreateSongDynamoError(t *testing.T) {
	s, mr := setupTestServer(t)
	defer mr.Close()

	s.ddb.(*mockDynamoDB).err = fmt.Errorf("simulated dynamo failure")

	w := doRequest(s, "POST", "/songs", `{"id":"song1","title":"T","artist":"A","album":"B","genre":"P"}`)

	if w.Code != http.StatusInternalServerError {
		t.Errorf("expected 500, got %d", w.Code)
	}
}

func TestGetSongCacheMiss(t *testing.T) {
	s, mr := setupTestServer(t)
	defer mr.Close()

	doRequest(s, "POST", "/songs", `{"id":"song1","title":"Cached Song","artist":"Artist","album":"Album","genre":"Rock"}`)

	w := doRequest(s, "GET", "/songs/song1", "")

	if w.Code != http.StatusOK {
		t.Errorf("expected 200, got %d", w.Code)
	}
	if w.Header().Get("X-Cache") != "MISS" {
		t.Errorf("expected X-Cache=MISS, got %q", w.Header().Get("X-Cache"))
	}
	body := parseBody(t, w)
	if body["title"] != "Cached Song" {
		t.Errorf("expected title=Cached Song, got %v", body["title"])
	}
}

func TestGetSongCacheHit(t *testing.T) {
	s, mr := setupTestServer(t)
	defer mr.Close()

	doRequest(s, "POST", "/songs", `{"id":"song1","title":"Cached Song","artist":"Artist","album":"Album","genre":"Rock"}`)
	doRequest(s, "GET", "/songs/song1", "") // populate cache

	w := doRequest(s, "GET", "/songs/song1", "")

	if w.Code != http.StatusOK {
		t.Errorf("expected 200, got %d", w.Code)
	}
	if w.Header().Get("X-Cache") != "HIT" {
		t.Errorf("expected X-Cache=HIT, got %q", w.Header().Get("X-Cache"))
	}
}

func TestGetSongNotFound(t *testing.T) {
	s, mr := setupTestServer(t)
	defer mr.Close()

	w := doRequest(s, "GET", "/songs/nonexistent", "")

	if w.Code != http.StatusNotFound {
		t.Errorf("expected 404, got %d", w.Code)
	}
}

func TestGetSongDynamoError(t *testing.T) {
	s, mr := setupTestServer(t)
	defer mr.Close()

	s.ddb.(*mockDynamoDB).err = fmt.Errorf("simulated dynamo failure")

	w := doRequest(s, "GET", "/songs/song1", "")

	if w.Code != http.StatusInternalServerError {
		t.Errorf("expected 500, got %d", w.Code)
	}
}

func TestUpdateSong(t *testing.T) {
	s, mr := setupTestServer(t)
	defer mr.Close()

	doRequest(s, "POST", "/songs", `{"id":"song1","title":"Original","artist":"Artist","album":"Album","genre":"Pop"}`)
	doRequest(s, "GET", "/songs/song1", "") // populate cache

	w := doRequest(s, "PUT", "/songs/song1", `{"title":"Updated","artist":"New Artist","album":"New Album","genre":"Rock"}`)

	if w.Code != http.StatusOK {
		t.Errorf("expected 200, got %d", w.Code)
	}
	body := parseBody(t, w)
	if body["title"] != "Updated" {
		t.Errorf("expected title=Updated, got %v", body["title"])
	}
	if body["id"] != "song1" {
		t.Errorf("expected id=song1, got %v", body["id"])
	}
}

func TestUpdateSongInvalidatesCache(t *testing.T) {
	s, mr := setupTestServer(t)
	defer mr.Close()

	doRequest(s, "POST", "/songs", `{"id":"song1","title":"Original","artist":"A","album":"B","genre":"P"}`)
	doRequest(s, "GET", "/songs/song1", "") // populate cache

	// verify cache is populated
	w := doRequest(s, "GET", "/songs/song1", "")
	if w.Header().Get("X-Cache") != "HIT" {
		t.Fatalf("expected cache HIT before update, got %q", w.Header().Get("X-Cache"))
	}

	// update should invalidate cache
	doRequest(s, "PUT", "/songs/song1", `{"title":"Updated","artist":"A","album":"B","genre":"P"}`)

	w = doRequest(s, "GET", "/songs/song1", "")
	if w.Header().Get("X-Cache") != "MISS" {
		t.Errorf("expected cache MISS after update, got %q", w.Header().Get("X-Cache"))
	}
	body := parseBody(t, w)
	if body["title"] != "Updated" {
		t.Errorf("expected title=Updated after invalidation, got %v", body["title"])
	}
}

func TestUpdateSongInvalidBody(t *testing.T) {
	s, mr := setupTestServer(t)
	defer mr.Close()

	w := doRequest(s, "PUT", "/songs/song1", "not json")

	if w.Code != http.StatusBadRequest {
		t.Errorf("expected 400, got %d", w.Code)
	}
}
