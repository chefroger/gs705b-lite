package main

import (
	"path/filepath"
	"testing"
	"time"
)

func TestReminderPersistsAndRingsOffline(t *testing.T) {
	path := filepath.Join(t.TempDir(), "reminders.json")
	store, err := openReminderStore(path)
	if err != nil {
		t.Fatal(err)
	}
	now := time.Now()
	tile := make([]byte, reminderLabelBytes)
	tile[0] = 0x80
	first := store.apply(reminderCommand{Action: "add", Kind: "timer", Seconds: 5, Label: "煮面", LabelTile: tile, Now: now.UnixMilli()})
	second := store.apply(reminderCommand{Action: "add", Kind: "reminder", Seconds: 8, Label: "关火", Now: now.UnixMilli()})
	if first.Status != "ok" || second.Status != "ok" {
		t.Fatalf("creation failed: %v, %v", first, second)
	}

	store, err = openReminderStore(path)
	if err != nil {
		t.Fatal(err)
	}
	store.syncClock(now.Add(10 * time.Second).UnixMilli())
	if started, ring, err := store.poll(); !started || !ring || err != nil {
		t.Fatalf("restored reminder did not ring: %v %v %v", started, ring, err)
	}
	if info := store.summary(); info.Due != 2 || info.DueKind != "timer" || len(info.LabelTile) != reminderLabelBytes {
		t.Fatalf("missing alarm or saved label: due %d, kind %q, label bytes %d", info.Due, info.DueKind, len(info.LabelTile))
	}
	if dismissed, err := store.dismiss(); !dismissed || err != nil || store.summary().Due != 1 {
		t.Fatal("tapping should dismiss only the first due item")
	}
	if started, ring, err := store.poll(); !started || !ring || err != nil {
		t.Fatal("the next due item should ring independently")
	}
}

func TestReminderCancellationDisambiguatesAndPreservesOtherEntries(t *testing.T) {
	store, err := openReminderStore(filepath.Join(t.TempDir(), "reminders.json"))
	if err != nil {
		t.Fatal(err)
	}
	for _, label := range []string{"煮面", "烤箱"} {
		if result := store.apply(reminderCommand{Action: "add", Kind: "timer", Seconds: 300, Label: label}); result.Status != "ok" {
			t.Fatalf("creation failed: %v", result)
		}
	}
	if result := store.apply(reminderCommand{Action: "cancel", Kind: "timer"}); result.Status != "ambiguous" {
		t.Fatalf("expected a named target: %v", result)
	}
	if result := store.apply(reminderCommand{Action: "cancel", Kind: "timer", Label: "煮面"}); result.Status != "ok" || result.Count != 1 {
		t.Fatalf("named cancellation failed: %v", result)
	}
	if result := store.apply(reminderCommand{Action: "list"}); result.Count != 1 {
		t.Fatalf("another timer should still exist: %v", result)
	}
}

func TestAgendaExcludesTimersAndLaterReminders(t *testing.T) {
	store, err := openReminderStore(filepath.Join(t.TempDir(), "reminders.json"))
	if err != nil {
		t.Fatal(err)
	}
	now := time.Now()
	for _, cmd := range []reminderCommand{
		{Action: "add", Kind: "timer", Seconds: 300},
		{Action: "add", Kind: "reminder", Seconds: 300},
		{Action: "add", Kind: "reminder", Seconds: 7200},
	} {
		if result := store.apply(cmd); result.Status != "ok" {
			t.Fatalf("creation failed: %v", result)
		}
	}
	if result := store.apply(reminderCommand{Action: "day", Due: now.Add(time.Hour).Unix()}); result.Status != "ok" || result.Count != 1 {
		t.Fatalf("agenda should include only the reminder before the boundary: %v", result)
	}
}
