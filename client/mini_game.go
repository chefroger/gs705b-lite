package main

import (
	"fmt"
	"math/rand"
)

type miniGameKind uint8

const (
	noMiniGame miniGameKind = iota
	gameMenu
	rockPaperScissors
	diceGame
	mathGame
)

type miniGame struct {
	kind     miniGameKind
	left     int
	right    int
	choices  [3]int
	rounds   int
	score    int
	reaction expression
	message  string
}

func miniGameButtonContains(x, y int) bool {
	return x >= 373 && x < 493 && y >= 11 && y < 53
}

func miniGameChoice(x, y int) int {
	if y < 270 || y >= 372 {
		return -1
	}
	for i := 0; i < 3; i++ {
		left := 56 + i*234
		if x >= left && x < left+220 {
			return i
		}
	}
	return -1
}

func (g *miniGame) mathQuestion() {
	g.left, g.right = 1+rand.Intn(12), 1+rand.Intn(12)
	answer := g.left + g.right
	g.choices = [3]int{answer, answer + 1, answer - 1}
	rand.Shuffle(len(g.choices), func(i, j int) { g.choices[i], g.choices[j] = g.choices[j], g.choices[i] })
	g.message = ""
}

func (g *miniGame) touch(x, y int) {
	if y >= 407 && y < 461 {
		switch {
		case x >= 46 && x < 227:
			if g.kind == gameMenu {
				*g = miniGame{}
			} else {
				*g = miniGame{kind: gameMenu}
			}
		case g.kind == mathGame && x >= 505 && x < 754 && g.message != "":
			g.mathQuestion()
		}
		return
	}
	choice := miniGameChoice(x, y)
	if choice == -1 {
		return
	}
	g.reaction = neutral
	switch g.kind {
	case gameMenu:
		g.kind = [...]miniGameKind{rockPaperScissors, diceGame, mathGame}[choice]
		if g.kind == mathGame {
			g.mathQuestion()
		}
	case rockPaperScissors:
		robot := rand.Intn(3)
		hands := [...]string{"ROCK", "PAPER", "SCISSORS"}
		g.rounds++
		result := "DRAW"
		switch (choice - robot + 3) % 3 {
		case 1:
			g.score++
			g.reaction, result = happy, "YOU WIN"
		case 2:
			g.reaction, result = determined, "ROBOT WINS"
		}
		g.message = "ROBOT " + hands[robot] + "   " + result
	case diceGame:
		if choice != 1 {
			return
		}
		g.message = fmt.Sprintf("YOU ROLLED %d", 1+rand.Intn(6))
		g.reaction = surprised
	case mathGame:
		if g.message != "" {
			return
		}
		g.rounds++
		if g.choices[choice] == g.left+g.right {
			g.score++
			g.message, g.reaction = "CORRECT", happy
		} else {
			g.message, g.reaction = fmt.Sprintf("ANSWER %d", g.left+g.right), affectionate
		}
	}
}

func (fb *Framebuffer) drawMiniGame(game miniGame, t float64) {
	title, prompt := "PLAY", "CHOOSE A GAME"
	choices := [3]string{"ROCK PAPER", "DICE", "QUICK MATH"}
	switch game.kind {
	case rockPaperScissors:
		title, prompt = "ROCK PAPER SCISSORS", "PICK YOUR HAND"
		choices = [3]string{"ROCK", "PAPER", "SCISSORS"}
	case diceGame:
		title, prompt = "DICE", "TAP THE DIE"
		choices = [3]string{"", "ROLL", ""}
	case mathGame:
		title = "QUICK MATH"
		prompt = fmt.Sprintf("%d + %d = ?", game.left, game.right)
		for i, value := range game.choices {
			choices[i] = fmt.Sprint(value)
		}
	}
	fb.DrawTextLeft(title, 46, 76, 3, 0xa1d9f8)
	fb.FillRoundRect(338, 111, 124, 58, 29, 0xf0f6ff)
	fb.FillRoundRect(349, 121, 102, 39, 19, 0x080f1d)
	pose := expressionPose(game.reaction, t, 0)
	for i, eye := range [...]eyePose{pose.left, pose.right} {
		eye.width *= .25
		eye.height *= .25
		eye.arch *= .25
		eye.tilt *= .25
		fb.drawExpressiveEye(380+i*40, 140, eye, false)
	}
	if game.message != "" {
		prompt = game.message
	}
	fb.DrawTextCentered(prompt, 219, 3, 0xe5f2ff)
	for i, label := range choices {
		if label == "" {
			continue
		}
		x := 56 + i*234
		fb.FillRoundRect(x, 270, 220, 102, 18, 0x1a324c)
		fb.DrawTextAtCenter(label, x+110, 322, 3, 0xa8e6ff)
	}
	if game.rounds > 0 {
		fb.DrawTextCentered(fmt.Sprintf("SCORE %d/%d", game.score, game.rounds), 432, 2, 0x9ab6cb)
	}
	fb.FillRoundRect(46, 407, 181, 54, 18, 0x142439)
	fb.DrawTextAtCenter("BACK", 137, 434, 3, 0xbccfe1)
	if game.kind == mathGame && game.message != "" {
		fb.FillRoundRect(505, 407, 249, 54, 18, 0x20506c)
		fb.DrawTextAtCenter("NEXT", 630, 434, 3, 0xffffff)
	}
}
