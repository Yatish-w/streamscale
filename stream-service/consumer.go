package main

import (
	"context"
	"encoding/json"
	"log"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/sqs"
	"github.com/aws/aws-sdk-go-v2/service/sqs/types"
)

const (
	maxMessages     = 10
	waitTimeSeconds = 5
	workerCount     = 4
)

// startConsumer launches a pool of workers that poll SQS and process play events.
func (s *Server) startConsumer() {
	log.Printf("starting %d consumer workers", workerCount)
	msgCh := make(chan types.Message, workerCount*2)

	// poller goroutine - long-polls SQS and fans out to workers
	go s.pollSQS(msgCh)

	// worker pool
	for i := 0; i < workerCount; i++ {
		go s.processMessages(i, msgCh)
	}
}

func (s *Server) pollSQS(msgCh chan<- types.Message) {
	for {
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		out, err := s.sqs.ReceiveMessage(ctx, &sqs.ReceiveMessageInput{
			QueueUrl:            aws.String(s.queueURL),
			MaxNumberOfMessages: maxMessages,
			WaitTimeSeconds:     waitTimeSeconds,
		})
		cancel()

		if err != nil {
			log.Printf("sqs receive error: %v", err)
			time.Sleep(2 * time.Second)
			continue
		}

		for _, msg := range out.Messages {
			msgCh <- msg
		}
	}
}

func (s *Server) processMessages(workerID int, msgCh <-chan types.Message) {
	for msg := range msgCh {
		if err := s.handleMessage(msg); err != nil {
			log.Printf("worker %d: failed to process message %s: %v", workerID, aws.ToString(msg.MessageId), err)
			// message stays in queue and reappears after visibility timeout
			continue
		}

		// delete on success
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		_, err := s.sqs.DeleteMessage(ctx, &sqs.DeleteMessageInput{
			QueueUrl:      aws.String(s.queueURL),
			ReceiptHandle: msg.ReceiptHandle,
		})
		cancel()
		if err != nil {
			log.Printf("worker %d: delete message error: %v", workerID, err)
		}
	}
}

func (s *Server) handleMessage(msg types.Message) error {
	var evt PlayEvent
	if err := json.Unmarshal([]byte(aws.ToString(msg.Body)), &evt); err != nil {
		// bad message - log and discard (don't retry malformed JSON)
		log.Printf("malformed message body: %s", aws.ToString(msg.Body))
		return nil
	}

	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()

	// If the event carries an event_id and we have a dedup table, use
	// idempotent processing to avoid double-counting from SQS redeliveries.
	if evt.EventID != "" && s.dedupTableName != "" {
		return incrementPlayCountIdempotent(ctx, s.ddb, s.tableName, s.dedupTableName, evt.SongID, evt.EventID)
	}

	// Fallback for old messages without event_id
	return incrementPlayCount(ctx, s.ddb, s.tableName, evt.SongID)
}
