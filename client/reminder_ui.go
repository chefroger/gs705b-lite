package main

import (
	"fmt"
	"time"
)

func reminderCountdown(info reminderSummary) string {
	hour, tail := info.Seconds/3600, info.Seconds%3600
	return fmt.Sprintf("NEXT %02d:%02d:%02d [%d]", hour, tail/60, tail%60, info.Pending)
}

func (a *App) runReminders() {
	chime := wakeChime()
	tone := append(append(append([]byte(nil), chime...), make([]byte, 3200)...), chime...)
	ticker := time.NewTicker(250 * time.Millisecond)
	defer ticker.Stop()
	reported := false
	for {
		started, ring, err := a.reminders.poll()
		if err != nil && !reported {
			fmt.Printf("[REMINDER] Could not update storage: %v\n", err)
		}
		reported = err != nil
		if started {
			wakeBacklight()
		}
		if ring {
			select {
			case a.reminderCh <- tone:
			default:
			}
		}
		<-ticker.C
	}
}

func (fb *Framebuffer) drawReminderLabel(info reminderSummary) {
	if len(info.LabelTile) != reminderLabelBytes {
		label := "REMINDER DUE"
		if info.DueKind == "timer" {
			label = "TIMER DONE"
		}
		fb.DrawTextCentered(label, 391, 2, 0xf9c883)
		return
	}
	left, top := (fbW-reminderLabelWidth)/2, 345
	fb.FillRoundRect(left-12, top, reminderLabelWidth+24, reminderLabelHeight, 17, 0x142439)
	for y := 0; y < reminderLabelHeight; y++ {
		for x := 0; x < reminderLabelWidth; x++ {
			offset := y*reminderLabelWidth + x
			if info.LabelTile[offset/8]&(0x80>>uint(offset%8)) != 0 {
				fb.buf[(top+y)*fbW+left+x] = 0xf9dfaa
			}
		}
	}
}
