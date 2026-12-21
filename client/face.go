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

	if mood == neutral || mood == attentive || mood == curious || mood == affectionate {
		if blink := math.Abs(math.Mod(t, 4.9) - 4.6); blink < .12 {
			closure := .12 + .88*taper(blink, .12)
			pose.left.height *= closure
			pose.right.height *= closure
			pose.left.arch *= closure
			pose.right.arch *= closure
		}
	}
	x, y := int(pose.x), 211+bob+int(pose.y)
	dim := (!st.Connected && !st.Demo) || mood == sleeping
	fb.drawExpressiveEye(296+x, y, pose.left, dim)
	fb.drawExpressiveEye(504+x, y, pose.right, dim)
}

func (fb *Framebuffer) drawExpressiveEye(x, y int, eye eyePose, dim bool) {
	const widthScale, heightScale = 2.0, 2.24
	eye.width *= widthScale
	eye.height *= heightScale
	eye.arch *= heightScale
	eye.tilt *= heightScale
	glow, core, light := uint32(0x14365e), uint32(0x249fff), uint32(0x8de4ff)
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
	var gradient [64]uint32
	for i := range gradient {
		gradient[i] = mixColor(light, core, i, len(gradient)-1)
	}
	extent := max(1, int(eye.height+math.Abs(eye.tilt)+math.Abs(eye.arch)))
	for column := -int(eye.width); column <= int(eye.width); column++ {
		u := float64(column) / eye.width
		w := math.Sqrt(max(0, 1-u*u))
		center := y + int(eye.tilt*u-eye.arch*(1-u*u))
		h := int(eye.height * w)
		px := x + column
		if px < 0 || px >= fbW {
			continue
		}
		for row := max(0, center-h); row <= min(fbH-1, center+h); row++ {
			shade := (row - y + extent) * (len(gradient) - 1) / (2 * extent)
			fb.buf[row*fbW+px] = gradient[max(0, min(len(gradient)-1, shade))]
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
