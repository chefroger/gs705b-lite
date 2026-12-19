package main

import (
	"math"
	"strings"
	"time"
)

type expression uint8

const (
	neutral expression = iota
	attentive
	curious
	confused
	surprised
	alert
	scared
	determined
	annoyed
	worried
	sad
	affectionate
	relieved
	happy
	laughing
	sleeping
	waking
)

type eyePose struct {
	width, height float64
	arch, tilt    float64
}

type facePose struct {
	left, right eyePose
	x, y, bob   float64
}

var expressionNames = [...]string{
	"CALM", "ATTENTIVE", "CURIOUS", "CONFUSED", "SURPRISED", "ALERT", "SCARED",
	"DETERMINED", "ANNOYED", "WORRIED", "SAD", "AFFECTION", "RELIEVED", "HAPPY", "LAUGHING", "ASLEEP", "WAKING",
}

var demoExpressions = [...]expression{
	neutral, curious, attentive, confused, surprised, alert, scared, determined, annoyed,
	worried, sad, affectionate, relieved, happy, laughing, sleeping, waking,
}

const (
	demoSlot     = 1700 * time.Millisecond
	demoDuration = time.Duration(len(demoExpressions)) * demoSlot
)

func demoFrame(elapsed time.Duration) (index int, age float64, active bool) {
	if elapsed < 0 || elapsed >= demoDuration {
		return 0, 0, false
	}
	return int(elapsed / demoSlot), (elapsed % demoSlot).Seconds(), true
}

func pair(width, height, arch, slope float64) facePose {
	return facePose{left: eyePose{width, height, arch, slope}, right: eyePose{width, height, arch, -slope}}
}

func expressionPose(mood expression, t, level float64) facePose {
	breath := math.Sin(2 * t)
	var pose facePose
	switch mood {
	case attentive:
		pose = pair(35, 38+8*level, 0, 0)
		pose.y = -3
	case curious:
		pose = pair(32, 33, 3, 3)
		pose.left.height = 45
		pose.right.height = 24
		pose.x, pose.y = 17*math.Sin(2.3*t), -10
	case confused:
		pose = pair(34, 15, -4, -7)
		pose.left.height = 28
		pose.right.width = 27
		pose.x = 16 * math.Sin(3*t)
	case surprised:
		jolt := math.Exp(-4*t) * math.Sin(14*t)
		pose = pair(28, 53-5*taper(t, 1.5), 0, 0)
		pose.y, pose.bob = -10, -13*jolt
	case alert:
		pose = pair(42, 13, 0, 1)
		pose.x = 22 * math.Tanh(3*math.Sin(4*t))
		pose.y = -6
	case scared:
		pose = pair(22, 38, 0, 0)
		pose.x, pose.y = -13+3*math.Sin(27*t)*math.Exp(-t), -15
		pose.bob = 5
	case determined:
		pose = pair(41, 18, 0, 12)
		pose.y = -2
	case annoyed:
		pose = pair(42, 10, -1, 10)
		pose.left.height = 15
		pose.x, pose.y = 16, 7
	case worried:
		pose = pair(32, 27, -3, -9)
		pose.x, pose.y = 5*math.Sin(4*t), 5
	case sad:
		pose = pair(31, 17, -2, -9)
		pose.x, pose.y, pose.bob = -9, 17, 7
	case affectionate:
		pose = pair(37, 11, 15, -2)
		pose.x, pose.y, pose.bob = 9*breath, 5, -3*breath
	case relieved:
		open := taper(t, 1.25)
		pose = pair(39, 5+16*open, 9-5*open, 0)
		pose.y, pose.bob = 3+8*open, 6*open
	case happy:
		pose = pair(43, 12, 24, 0)
		pose.y, pose.bob = -5, -5*breath
	case laughing:
		bounce := math.Abs(math.Sin(12 * t))
		pose = pair(40, 8+3*bounce, 21, 0)
		pose.y, pose.bob = -3, -12*bounce
	case sleeping:
		pose = pair(29, 3, -6, 0)
		pose.y, pose.bob = 17, 5+2*breath
	case waking:
		open := taper(t, .55)
		pose = pair(23+11*open, 3+38*open, 0, 0)
		pose.y, pose.bob = 12-20*open, 4-9*math.Sin(math.Pi*open)
	default:
		pose = pair(35, 33+5*level, 0, 0)
	}
	return pose
}

// Cubic easing keeps the eyelids and shell moving smoothly as the pose changes.
func taper(age, duration float64) float64 {
	p := min(1, max(0, age/duration))
	return p * p * (3 - 2*p)
}

func blendPose(from, to facePose, amount float64) facePose {
	mix := func(a, b float64) float64 { return a + (b-a)*amount }
	eye := func(a, b eyePose) eyePose {
		return eyePose{mix(a.width, b.width), mix(a.height, b.height), mix(a.arch, b.arch), mix(a.tilt, b.tilt)}
	}
	return facePose{
		left: eye(from.left, to.left), right: eye(from.right, to.right),
		x: mix(from.x, to.x), y: mix(from.y, to.y), bob: mix(from.bob, to.bob),
	}
}

type emotionWords struct {
	mood  expression
	words string
}

var requestedExpressions = [...]emotionWords{
	{laughing, "大笑|哈哈大笑"}, {affectionate, "温柔|喜欢|亲昵"},
	{relieved, "松一口气|释然|放松"}, {happy, "开心|高兴|喜悦"},
	{curious, "好奇"}, {confused, "疑惑|困惑|不解"}, {surprised, "惊讶|吃惊"},
	{alert, "警觉|警惕"}, {scared, "害怕|受惊|紧张"}, {determined, "坚定|专注"},
	{annoyed, "生气|恼火|不满"}, {worried, "担心|担忧"}, {sad, "难过|伤心|悲伤"},
	{sleeping, "睡觉|困倦"}, {waking, "苏醒|醒来"}, {attentive, "聆听|认真听"},
	{neutral, "平静|安静"},
}

var responseEmotions = [...]emotionWords{
	{affectionate, "抱抱你|给你一个拥抱|我陪着你|我会陪着你"},
	{laughing, "哈哈哈|哈哈，|哈哈！"},
	{surprised, "没想到！|太意外了|真没想到"},
	{relieved, "松了一口气|终于放心了|幸好没事"},
	{happy, "恭喜你|为你高兴|真棒|太好了|真替你开心"},
	{determined, "我们一定能|我会尽力|我们来解决"},
}

var contextEmotions = [...]emotionWords{
	{sad, "我很难过|我好难过|我很伤心|我好伤心|我很悲伤"},
	{worried, "我很担心|我好担心|我有点担心|我很焦虑"},
	{scared, "我很害怕|我好害怕|我有点害怕|我好紧张"},
	{annoyed, "我很生气|我好生气|我快气死了"},
	{happy, "我很开心|我好开心|我很高兴|我好高兴"},
}

func matchEmotion(text string, rules []emotionWords) (expression, bool) {
	for _, rule := range rules {
		for _, word := range strings.Split(rule.words, "|") {
			if strings.Contains(text, word) {
				return rule.mood, true
			}
		}
	}
	return neutral, false
}

func requestedExpression(text string) (expression, bool) {
	if !strings.Contains(text, "表情") {
		return neutral, false
	}
	for _, prefix := range [...]string{"做个", "做一个", "做出", "做一下", "表演", "展示", "来个", "给我看"} {
		if _, after, found := strings.Cut(text, prefix); found {
			if before, _, ok := strings.Cut(after, "表情"); ok {
				return matchEmotion(before, requestedExpressions[:])
			}
		}
	}
	return neutral, false
}
