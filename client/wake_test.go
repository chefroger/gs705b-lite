package main

import (
	"bytes"
	"testing"
)

func TestWakeDetectorBuffersOnlyShortVoiceCandidates(t *testing.T) {
	const frameSize = 640 // 20 ms
	var d wakeDetector
	frame := make([]byte, frameSize)
	for i := 0; i < 200; i++ {
		if d.feed(frame, 100) != nil {
			t.Fatal("silence created a wake candidate")
		}
	}
	for i := 0; i < 32; i++ {
		if d.feed(frame, 1000) != nil {
			t.Fatal("candidate was sent before the phrase ended")
		}
	}
	for i := 1; i < wakeEndSilence/frameSize; i++ {
		if d.feed(frame, 100) != nil {
			t.Fatal("candidate was sent before the silence window ended")
		}
	}
	packet := d.feed(frame, 100)
	wantSize := len(wakeMagic) + wakePreroll + 32*frameSize + wakeEndSilence
	if !bytes.HasPrefix(packet, []byte(wakeMagic)) || len(packet) != wantSize {
		t.Fatalf("got %d bytes, want %d bytes including the wake header", len(packet), wantSize)
	}

	for i := 0; i < 2*wakeMaxBytes/frameSize; i++ {
		if d.feed(frame, 1000) != nil {
			t.Fatal("long speech was split into multiple wake candidates")
		}
	}
	for i := 0; i < wakeEndSilence/frameSize+1; i++ {
		if d.feed(frame, 100) != nil {
			t.Fatal("long speech was uploaded")
		}
	}
}
