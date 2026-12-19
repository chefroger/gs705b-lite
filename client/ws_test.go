package main

import (
	"bufio"
	"bytes"
	"testing"
)

func TestReadFragmentedMessage(t *testing.T) {
	wire := []byte{wsOpText, 3, 'a', 'b', 'c', 0x80, 2, 'd', 'e'}
	ws := &WSConn{br: bufio.NewReader(bytes.NewReader(wire))}
	op, message, err := ws.ReadMessage()
	if err != nil || op != wsOpText || string(message) != "abcde" {
		t.Fatalf("ReadMessage = %d, %q, %v", op, message, err)
	}
}

func TestIncomingMessageBudget(t *testing.T) {
	if err := validateIncomingFrameSize(wsOpBinary, true, maxWSMessageBytes-1, 1); err != nil {
		t.Fatal(err)
	}
	if err := validateIncomingFrameSize(0, true, maxWSMessageBytes-1, 2); err == nil {
		t.Fatal("continuation exceeded the cumulative message budget")
	}
	if err := validateIncomingFrameSize(wsOpPing, true, maxWSMessageBytes, 4); err != nil {
		t.Fatal("ping must not consume the fragmented message budget", err)
	}
	if err := validateIncomingFrameSize(11, false, maxWSMessageBytes, 1); err == nil {
		t.Fatal("reserved opcode must not be accepted into the message buffer")
	}
}
