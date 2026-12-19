package main

import "math"

const (
	wakeButtonX = 590
	wakeButtonY = 404
	wakeButtonW = 182
	wakeButtonH = 52
)

func wakeButtonContains(x, y int) bool {
	return x >= wakeButtonX && x < wakeButtonX+wakeButtonW &&
		y >= wakeButtonY && y < wakeButtonY+wakeButtonH
}

func demoButtonContains(x, y int) bool {
	return x >= 28 && x < 208 && y >= 404 && y < 456
}

func mixColor(top, bottom uint32, y, height int) uint32 {
	var color uint32
	for shift := 0; shift < 24; shift += 8 {
		a := int(top>>shift) & 255
		b := int(bottom>>shift) & 255
		color |= uint32(a+(b-a)*y/height) << shift
	}
	return color
}

func (fb *Framebuffer) drawEllipse(x, y, rx, ry int, top, bottom uint32, scanlines bool) {
	for row := -ry; row <= ry; row++ {
		ratio := float64(row) / float64(ry)
		dx := int(float64(rx) * math.Sqrt(1-ratio*ratio))
		color := mixColor(top, bottom, row+ry, 2*ry)
		if scanlines && row%4 == 0 {
			color = mixColor(color, 0x2b8ef5, 1, 4)
		}
		fb.FillRect(x-dx, y+row, 2*dx+1, 1, color)
	}
}

func (fb *Framebuffer) drawRobotFace(st UIState, t float64) {
	mood, age := st.Expression, st.ExpressionAge
	pose := expressionPose(mood, age, st.Level)
	if st.Demo {
		if st.DemoIndex > 0 {
			previous := expressionPose(demoExpressions[st.DemoIndex-1], demoSlot.Seconds(), 0)
			pose = blendPose(previous, pose, taper(age, .27))
		}
	} else {
		pose = blendPose(expressionPose(st.PreviousExpression, st.PreviousExpressionAge, st.Level), pose, taper(age, .23))
	}
	bob := int(2*math.Sin(t*2) + pose.bob)
	fb.drawEllipse(400, 378, 166, 12, 0x111c2d, 0x0b1020, false)
	fb.drawEllipse(400, 231+bob, 239, 146, 0xe3eaf1, 0x8297b2, false)
	fb.drawEllipse(400, 226+bob, 231, 139, 0xf9fcff, 0xd0dce9, false)
	fb.FillRoundRect(199, 134+bob, 402, 192, 93, 0xa8b9cf)
	fb.FillRoundRect(207, 140+bob, 386, 177, 87, 0x070c17)
	fb.FillRoundRect(226, 151+bob, 348, 154, 75, 0x111d30)
	fb.FillRoundRect(234, 160+bob, 332, 145, 70, 0x080f1d)
	fb.FillRoundRect(345, 153+bob, 110, 3, 1, 0x34435a)

	if mood == neutral || mood == attentive || mood == curious || mood == affectionate {
		if blink := math.Abs(math.Mod(t, 4.9) - 4.6); blink < .12 {
			closure := .12 + .88*taper(blink, .12)
			pose.left.height *= closure
			pose.right.height *= closure
			pose.left.arch *= closure
			pose.right.arch *= closure
		}
	}
	x, y := int(pose.x), 229+bob+int(pose.y)
	dim := (!st.Connected && !st.Demo) || mood == sleeping
	fb.drawExpressiveEye(321+x, y, pose.left, dim)
	fb.drawExpressiveEye(479+x, y, pose.right, dim)
}

func (fb *Framebuffer) drawExpressiveEye(x, y int, eye eyePose, dim bool) {
	glow, core, light := uint32(0x14365e), uint32(0x249fff), uint32(0x99efff)
	if dim {
		glow, core, light = 0x172746, 0x416385, 0x6995b1
	}
	for column := -int(eye.width) - 3; column <= int(eye.width)+3; column++ {
		u := float64(column) / (eye.width + 4)
		w := math.Sqrt(1 - u*u)
		center := y + int(eye.tilt*u-eye.arch*(1-u*u))
		h := int((eye.height + 4) * w)
		fb.FillRect(x+column, center-h, 1, 2*h+1, glow)
	}
	const bands = 6
	var shades [bands]uint32
	for band := range shades {
		shades[band] = mixColor(light, core, band, bands-1)
	}
	for column := -int(eye.width); column <= int(eye.width); column++ {
		u := float64(column) / eye.width
		w := math.Sqrt(max(0, 1-u*u))
		center := y + int(eye.tilt*u-eye.arch*(1-u*u))
		h := int(eye.height * w)
		height := 2*h + 1
		for band, shade := range shades {
			top, bottom := height*band/bands, height*(band+1)/bands
			fb.FillRect(x+column, center-h+top, 1, bottom-top, shade)
		}
	}
}

func (fb *Framebuffer) drawEye(x, y, rx, ry int, bright bool) {
	glow, top, bottom := uint32(0x152845), uint32(0x527fab), uint32(0x28527e)
	if bright {
		glow, top, bottom = 0x102f57, 0x95efff, 0x279dff
	}
	fb.drawEllipse(x, y, rx+5, ry+4, glow, 0x0c192c, false)
	fb.drawEllipse(x, y, rx, ry, top, bottom, bright)
}

func (fb *Framebuffer) drawIdleControls(st UIState, t float64) {
	fb.FillRoundRect(28, 404, 180, 52, 26, 0x142439)
	fb.drawEllipse(84, 430, 43, 21, 0xf5faff, 0xb1c4d8, false)
	fb.FillRoundRect(50, 415, 68, 28, 14, 0x0a1323)
	eyeHeight := 7
	if st.IdleResting || math.Mod(t, 5.1) > 4.9 {
		eyeHeight = 2
	}
	fb.drawEye(72, 429, 6, eyeHeight, st.Connected && !st.IdleResting)
	fb.drawEye(96, 429, 6, eyeHeight, st.Connected && !st.IdleResting)
	fb.DrawTextLeft("DEMO", 140, 422, 2, 0x97c9e6)

	if !st.WakeAvailable {
		return
	}
	label, color := "WAKE ON", uint32(0x68d6ff)
	switch {
	case st.WakeMuted:
		label, color = "WAKE OFF", 0x94a3b8
	case st.WakePaused:
		label, color = "WAKE PAUSED", 0xf8c472
	}
	fb.FillRoundRect(wakeButtonX, wakeButtonY, wakeButtonW, wakeButtonH, 26, 0x142439)
	fb.DrawTextLeft(label, wakeButtonX+24, wakeButtonY+18, 2, color)
}
