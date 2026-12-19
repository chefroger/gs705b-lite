package main

import "testing"

func TestLocalGameMathAndExit(t *testing.T) {
	g := miniGame{kind: gameMenu}
	g.touch(600, 320)
	if g.kind != mathGame {
		t.Fatal("third menu card should open quick math")
	}
	for i, value := range g.choices {
		if value == g.left+g.right {
			g.touch(100+i*234, 320)
			break
		}
	}
	if g.score != 1 || g.rounds != 1 || g.reaction != happy {
		t.Fatalf("correct answer did not earn a point: %+v", g)
	}
	g.touch(600, 434)
	if g.message != "" {
		t.Fatal("NEXT should allow a new answer")
	}
	g.touch(105, 434)
	g.touch(105, 434)
	if g.kind != noMiniGame {
		t.Fatal("BACK should exit via menu")
	}
}

func TestDiceOnlyRollsFromTheVisibleButton(t *testing.T) {
	g := miniGame{kind: diceGame}
	g.touch(90, 325)
	if g.message != "" {
		t.Fatal("blank card should not roll the die")
	}
	g.touch(410, 325)
	if g.message == "" {
		t.Fatal("visible roll button should produce a result")
	}
}
