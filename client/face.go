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
	bob := int(3 * math.Sin(t*2))
	fb.drawEllipse(400, 378, 166, 12, 0x111c2d, 0x0b1020, false)
	fb.drawEllipse(400, 231+bob, 239, 146, 0xe3eaf1, 0x8297b2, false)
	fb.drawEllipse(400, 226+bob, 231, 139, 0xf9fcff, 0xd0dce9, false)
	fb.FillRoundRect(199, 134+bob, 402, 192, 93, 0xa8b9cf)
	fb.FillRoundRect(207, 140+bob, 386, 177, 87, 0x070c17)
	fb.FillRoundRect(226, 151+bob, 348, 154, 75, 0x111d30)
	fb.FillRoundRect(234, 160+bob, 332, 145, 70, 0x080f1d)
	fb.FillRoundRect(345, 153+bob, 110, 3, 1, 0x34435a)

	gazeX, gazeY, eyeHeight := 0, bob+2, 39
	bright := st.Connected
	switch st.Mode {
	case "listening":
		eyeHeight += int(9 * min(st.Level, 1))
		if math.Mod(t, 4.6) > 4.4 {
			eyeHeight = 5
		}
	case "thinking":
		gazeX = int(24 * math.Sin(t*1.6))
		gazeY -= 10
		eyeHeight = 27
	case "speaking":
		eyeHeight = 30 + int(14*min(st.Level, 1)) + int(3*math.Sin(t*7))
	default:
		eyeHeight = 19
	}
	for _, x := range [...]int{321 + gazeX, 479 + gazeX} {
		y := 228 + gazeY
		fb.drawEye(x, y, 35, eyeHeight, bright)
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
	fb.drawEllipse(91, 430, 49, 23, 0xf5faff, 0xb1c4d8, false)
	fb.FillRoundRect(52, 413, 78, 32, 15, 0x0a1323)
	eyeHeight := 7
	if math.Mod(t, 5.1) > 4.9 {
		eyeHeight = 2
	}
	fb.drawEye(76, 429, 6, eyeHeight, st.Connected)
	fb.drawEye(106, 429, 6, eyeHeight, st.Connected)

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
