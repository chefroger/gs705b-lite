package main

import (
	"math"
	"testing"
	"time"
)

func TestExpressionDemoCoversEveryPose(t *testing.T) {
	seen := make(map[expression]bool)
	for i, mood := range demoExpressions {
		if seen[mood] {
			t.Fatalf("duplicate demo pose %s", expressionNames[mood])
		}
		seen[mood] = true
		index, age, active := demoFrame(time.Duration(i)*demoSlot + 900*time.Millisecond)
		if !active || index != i || math.Abs(age-.9) > .001 {
			t.Fatalf("demo slot %d resolved to %d at %v, active=%v", i, index, age, active)
		}
		for _, phase := range [...]float64{0, .3, .9, demoSlot.Seconds()} {
			p := expressionPose(mood, phase, 1)
			for _, eye := range [...]eyePose{p.left, p.right} {
				x := math.Abs(p.x) + eye.width + 4
				y := math.Abs(p.y) + math.Abs(eye.arch) + math.Abs(eye.tilt) + eye.height + 4
				if eye.height <= 0 || x >= 86 || y >= 69 {
					t.Fatalf("%s moves outside the visor at %.2fs: horizontal %.1f, vertical %.1f", expressionNames[mood], phase, x, y)
				}
			}
		}
	}
	if len(seen) != len(expressionNames) {
		t.Fatalf("demo has %d poses, want %d", len(seen), len(expressionNames))
	}
	if _, _, active := demoFrame(demoDuration); active {
		t.Fatal("demo did not return to the standby interface")
	}
}

func TestExpressionSelection(t *testing.T) {
	for _, tc := range []struct {
		text string
		mood expression
		ok   bool
	}{
		{"做一个开心的表情。", happy, true},
		{"展示一下惊讶的表情", surprised, true},
		{"给我看坚定的表情", determined, true},
		{"做一个平静的表情", neutral, true},
		{"我很难过", neutral, false},
		{"今天的天气怎么样", neutral, false},
	} {
		mood, ok := requestedExpression(tc.text)
		if mood != tc.mood || ok != tc.ok {
			t.Errorf("%q gave %v, %v, want %v, %v", tc.text, mood, ok, tc.mood, tc.ok)
		}
	}
	if mood, ok := matchEmotion("给你一个拥抱，我陪着你。", responseEmotions[:]); !ok || mood != affectionate {
		t.Fatal("comforting response should show affection")
	}
}

func TestRobotChangesExpressionWithConversation(t *testing.T) {
	app := NewApp("")
	app.setMode("listening")
	if mood := app.getUIState().Expression; mood != attentive {
		t.Fatalf("listening showed %v", mood)
	}
	app.applyState("thinking", "展示一下惊讶的表情")
	app.applyState("speaking", "好的，我来试试。")
	if mood := app.getUIState().Expression; mood != surprised {
		t.Fatalf("requested reaction was lost during playback: %v", mood)
	}
	app.setMode("listening")
	app.applyState("thinking", "我很难过")
	app.applyState("speaking", "我听到了。")
	if mood := app.getUIState().Expression; mood != affectionate {
		t.Fatalf("response to a sad user showed %v", mood)
	}
	app.setMode("idle")
	app.connected, app.wakeAvailable = true, true
	now := time.Now()
	app.demoStarted = now
	if !app.getUIState().Demo || app.wakeActive(now) {
		t.Fatal("local demo should be visible and pause wake uploads")
	}
	app.demoStarted = now.Add(-demoDuration - time.Second)
	if app.getUIState().Demo || !app.wakeActive(now) {
		t.Fatal("ending the demo should restore the dashboard and wake detection")
	}
}
