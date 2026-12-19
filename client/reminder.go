package main

import (
	"encoding/json"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"
)

const maxReminders = 20
const maxReminderSeconds = 7 * 86400
const reminderLabelWidth, reminderLabelHeight = 480, 52
const reminderLabelBytes = reminderLabelWidth * reminderLabelHeight / 8

type reminderCommand struct {
	ID        int    `json:"id"`
	Now       int64  `json:"now"` // Server time in Unix milliseconds.
	Action    string `json:"action"`
	Kind      string `json:"kind"`
	Label     string `json:"label"`
	Seconds   int    `json:"seconds"`
	LabelTile []byte `json:"label_tile"`
	Due       int64  `json:"due"` // Absolute reminder time in Unix seconds.
}

type reminderResult struct {
	Type    string `json:"type"`
	ID      int    `json:"id"`
	Status  string `json:"status"`
	Count   int    `json:"count"`
	Seconds int    `json:"seconds"`
}

type reminder struct {
	Kind      string `json:"kind"`
	Label     string `json:"label,omitempty"`
	Due       int64  `json:"due_ms"`
	LabelTile []byte `json:"label_tile,omitempty"`
}

type reminderSummary struct {
	Pending   int
	Due       int
	Seconds   int
	Kind      string
	DueKind   string
	LabelTile []byte
}

type reminderStore struct {
	mu        sync.Mutex
	path      string
	items     []reminder
	clock     time.Time
	syncedAt  time.Time
	ringing   time.Time
	nextChime time.Time
}

func openReminderStore(path string) (*reminderStore, error) {
	r := &reminderStore{path: path}
	data, err := os.ReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		return r, nil
	}
	if err != nil {
		return nil, err
	}
	if err := json.Unmarshal(data, &r.items); err != nil {
		return nil, err
	}
	if len(r.items) > maxReminders {
		return nil, errors.New("too many reminders in saved file")
	}
	for _, item := range r.items {
		if (item.Kind != "timer" && item.Kind != "reminder") || item.Due <= 0 || !validReminderLabel(item.LabelTile) {
			return nil, errors.New("invalid entry in saved reminders")
		}
	}
	return r, nil
}

func validReminderLabel(tile []byte) bool {
	return len(tile) == 0 || len(tile) == reminderLabelBytes
}

func (r *reminderStore) syncClock(unixMS int64) {
	clock := time.UnixMilli(unixMS)
	if clock.Year() < 2024 || clock.Year() > 2100 {
		return
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	r.clock, r.syncedAt = clock, time.Now()
}

// Between synchronizations the server time advances with the robot's monotonic clock.
func (r *reminderStore) now() time.Time {
	if r.syncedAt.IsZero() {
		return time.Now()
	}
	return r.clock.Add(time.Since(r.syncedAt))
}

func (r *reminderStore) save(items []reminder) error {
	data, err := json.Marshal(items)
	if err != nil {
		return err
	}
	file, err := os.CreateTemp(filepath.Dir(r.path), ".gs705b-reminders-*")
	if err != nil {
		return err
	}
	defer os.Remove(file.Name())
	_, err = file.Write(data)
	if err == nil {
		err = file.Sync()
	}
	if closeErr := file.Close(); err == nil {
		err = closeErr
	}
	if err != nil {
		return err
	}
	if err := os.Rename(file.Name(), r.path); err != nil {
		return err
	}
	if dir, err := os.Open(filepath.Dir(r.path)); err == nil {
		_ = dir.Sync()
		_ = dir.Close()
	}
	r.items = items
	return nil
}

func (r *reminderStore) summaryLocked(now time.Time) reminderSummary {
	var info reminderSummary
	var earliest, earliestDue int64
	for _, item := range r.items {
		if item.Due <= now.UnixMilli() {
			info.Due++
			if earliestDue == 0 || item.Due < earliestDue {
				earliestDue, info.DueKind, info.LabelTile = item.Due, item.Kind, item.LabelTile
			}
			continue
		}
		info.Pending++
		if earliest == 0 || item.Due < earliest {
			earliest, info.Kind = item.Due, item.Kind
		}
	}
	if earliest != 0 {
		info.Seconds = int((earliest - now.UnixMilli() + 999) / 1000)
	}
	return info
}

func (r *reminderStore) summary() reminderSummary {
	if r == nil {
		return reminderSummary{}
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.summaryLocked(r.now())
}

func (r *reminderStore) apply(cmd reminderCommand) reminderResult {
	result := reminderResult{Type: "reminder_result", ID: cmd.ID, Status: "unavailable"}
	if r == nil {
		return result
	}
	r.syncClock(cmd.Now)
	r.mu.Lock()
	defer r.mu.Unlock()
	now := r.now()
	if cmd.Action == "list" {
		info := r.summaryLocked(now)
		result.Status, result.Count = "ok", info.Pending
		result.Seconds = min(maxReminderSeconds, info.Seconds)
		return result
	}
	if cmd.Action == "day" {
		until := time.Unix(cmd.Due, 0)
		if !until.After(now) || until.Sub(now) > 26*time.Hour {
			return result
		}
		result.Status = "ok"
		for _, item := range r.items {
			if item.Kind == "reminder" && item.Due > now.UnixMilli() && item.Due < until.UnixMilli() {
				result.Count++
			}
		}
		return result
	}
	if (cmd.Kind != "timer" && cmd.Kind != "reminder") || len([]rune(cmd.Label)) > 40 || !validReminderLabel(cmd.LabelTile) {
		return result
	}
	if cmd.Action == "add" {
		if len(r.items) == maxReminders {
			result.Status = "full"
			return result
		}
		var due time.Time
		switch {
		case cmd.Seconds > 0 && cmd.Seconds <= maxReminderSeconds && cmd.Due == 0:
			due = now.Add(time.Duration(cmd.Seconds) * time.Second)
		case cmd.Seconds == 0 && cmd.Due > 0 && cmd.Kind == "reminder":
			due = time.Unix(cmd.Due, 0)
		default:
			return result
		}
		if !due.After(now) || due.Sub(now) > maxReminderSeconds*time.Second {
			return result
		}
		items := append(append([]reminder(nil), r.items...), reminder{Kind: cmd.Kind, Label: cmd.Label, Due: due.UnixMilli(), LabelTile: cmd.LabelTile})
		if r.save(items) == nil {
			result.Status, result.Count = "ok", 1
		}
		return result
	}
	if cmd.Action != "cancel" && cmd.Action != "cancel_all" {
		return result
	}
	var kept []reminder
	count := 0
	for _, item := range r.items {
		if item.Kind == cmd.Kind && (cmd.Label == "" || strings.EqualFold(item.Label, cmd.Label)) {
			count++
		} else {
			kept = append(kept, item)
		}
	}
	switch {
	case count == 0:
		result.Status = "missing"
	case count > 1 && cmd.Action == "cancel":
		result.Status = "ambiguous"
	case r.save(kept) == nil:
		result.Status, result.Count = "ok", count
	}
	return result
}

func (r *reminderStore) dismissLocked(now time.Time) error {
	index := -1
	for i, item := range r.items {
		if item.Due <= now.UnixMilli() && (index == -1 || item.Due < r.items[index].Due) {
			index = i
		}
	}
	if index < 0 {
		return nil
	}
	kept := append(append([]reminder(nil), r.items[:index]...), r.items[index+1:]...)
	if err := r.save(kept); err != nil {
		return err
	}
	r.ringing = time.Time{}
	return nil
}

func (r *reminderStore) dismiss() (bool, error) {
	if r == nil {
		return false, nil
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	now := r.now()
	if r.summaryLocked(now).Due == 0 {
		return false, nil
	}
	return true, r.dismissLocked(now)
}

func (r *reminderStore) poll() (started, chime bool, err error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	now, elapsedClock := r.now(), time.Now()
	// A device with a reset RTC waits for a trustworthy wall clock.
	if now.Year() < 2024 || r.summaryLocked(now).Due == 0 {
		r.ringing = time.Time{}
		return false, false, nil
	}
	if r.ringing.IsZero() {
		r.ringing, r.nextChime = elapsedClock, elapsedClock
		started = true
	}
	if elapsedClock.Sub(r.ringing) >= 20*time.Second {
		return false, false, r.dismissLocked(now)
	}
	if !elapsedClock.Before(r.nextChime) {
		r.nextChime = elapsedClock.Add(3 * time.Second)
		chime = true
	}
	return started, chime, nil
}
