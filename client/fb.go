package main

import (
	"bytes"
	"encoding/binary"
	"fmt"
	"image"
	"image/jpeg"
	"math"
	"os"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

const (
	// Physical framebuffer is 480x800 portrait; screen is mounted 90° CCW (landscape 800x480)
	physW = 480
	physH = 800

	// Logical landscape canvas (800x480)
	fbW = 800
	fbH = 480

	fbiogetVscreeninfo = 0x4600
	fbiopanDisplay     = 0x4606
)

type Framebuffer struct {
	file      *os.File
	mem       []byte
	vinfo     [160]byte // struct fb_var_screeninfo (160 bytes on 32-bit Linux)
	bpp       int
	stride    int
	pageBytes int
	rOff      uint32
	gOff      uint32
	bOff      uint32
	page      int
	buf       []uint32 // local logical 800x480 0x00RRGGBB backbuffer
}

func OpenFramebuffer(path string) (*Framebuffer, error) {
	f, err := os.OpenFile(path, os.O_RDWR, 0)
	if err != nil {
		return nil, err
	}
	var vinfo [160]byte
	if err := ioctl(f.Fd(), fbiogetVscreeninfo, uintptr(unsafe.Pointer(&vinfo[0]))); err != nil {
		f.Close()
		return nil, fmt.Errorf("FBIOGET_VSCREENINFO: %w", err)
	}
	bpp := int(binary.LittleEndian.Uint32(vinfo[24:28]))
	if bpp != 16 && bpp != 32 {
		bpp = 32
	}
	bytesPerPx := bpp / 8
	stride := physW * bytesPerPx
	pageBytes := stride * physH

	// struct fb_bitfield offsets in fb_var_screeninfo: red@36, green@48, blue@60
	rOff := binary.LittleEndian.Uint32(vinfo[36:40])
	gOff := binary.LittleEndian.Uint32(vinfo[48:52])
	bOff := binary.LittleEndian.Uint32(vinfo[60:64])
	if rOff == 0 && gOff == 0 && bOff == 0 {
		rOff, gOff, bOff = 16, 8, 0
	}

	mem, err := syscall.Mmap(int(f.Fd()), 0, pageBytes*2, syscall.PROT_READ|syscall.PROT_WRITE, syscall.MAP_SHARED)
	if err != nil {
		f.Close()
		return nil, fmt.Errorf("mmap fb0: %w", err)
	}
	fmt.Printf("[UI] fb0 opened: %dx%d %dbpp (R:%d G:%d B:%d)\n", physW, physH, bpp, rOff, gOff, bOff)
	return &Framebuffer{
		file:      f,
		mem:       mem,
		vinfo:     vinfo,
		bpp:       bpp,
		stride:    stride,
		pageBytes: pageBytes,
		rOff:      rOff,
		gOff:      gOff,
		bOff:      bOff,
		buf:       make([]uint32, fbW*fbH),
	}, nil
}

func (fb *Framebuffer) Close() {
	if fb.mem != nil {
		_ = syscall.Munmap(fb.mem)
	}
	if fb.file != nil {
		_ = fb.file.Close()
	}
}

func rgb565(r, g, b uint8) uint32 {
	return (uint32(r) << 16) | (uint32(g) << 8) | uint32(b)
}

func (fb *Framebuffer) Clear(c uint32) {
	for i := range fb.buf {
		fb.buf[i] = c
	}
}

func (fb *Framebuffer) FillRect(x, y, w, h int, c uint32) {
	x0, y0 := x, y
	x1, y1 := x+w, y+h
	if x0 < 0 {
		x0 = 0
	}
	if y0 < 0 {
		y0 = 0
	}
	if x1 > fbW {
		x1 = fbW
	}
	if y1 > fbH {
		y1 = fbH
	}
	for yy := y0; yy < y1; yy++ {
		row := yy * fbW
		for xx := x0; xx < x1; xx++ {
			fb.buf[row+xx] = c
		}
	}
}

func (fb *Framebuffer) FillCircle(cx, cy, r int, c uint32) {
	if r <= 0 {
		return
	}
	r2 := r * r
	for dy := -r; dy <= r; dy++ {
		yy := cy + dy
		if yy < 0 || yy >= fbH {
			continue
		}
		dxMax := int(math.Sqrt(float64(r2 - dy*dy)))
		x0 := cx - dxMax
		x1 := cx + dxMax
		if x0 < 0 {
			x0 = 0
		}
		if x1 >= fbW {
			x1 = fbW - 1
		}
		row := yy * fbW
		for xx := x0; xx <= x1; xx++ {
			fb.buf[row+xx] = c
		}
	}
}

func (fb *Framebuffer) FillRoundRect(x, y, w, h, r int, c uint32) {
	if w <= 0 || h <= 0 {
		return
	}
	if r*2 > w {
		r = w / 2
	}
	if r*2 > h {
		r = h / 2
	}
	fb.FillRect(x+r, y, w-2*r, h, c)
	fb.FillRect(x, y+r, r, h-2*r, c)
	fb.FillRect(x+w-r, y+r, r, h-2*r, c)
	fb.FillCircle(x+r, y+r, r, c)
	fb.FillCircle(x+w-r-1, y+r, r, c)
	fb.FillCircle(x+r, y+h-r-1, r, c)
	fb.FillCircle(x+w-r-1, y+h-r-1, r, c)
}

// Present rotates the logical 800x480 landscape buffer 90° CW into physical 480x800 fb0 and flips page.
func (fb *Framebuffer) Present() {
	off := fb.page * fb.pageBytes
	dst := fb.mem[off : off+fb.pageBytes]

	if fb.bpp == 32 {
		rOff, gOff, bOff := fb.rOff, fb.gOff, fb.bOff
		for ly := 0; ly < fbH; ly++ {
			px := physW - 1 - ly
			srcRow := ly * fbW
			dstOff := px * 4
			for lx := 0; lx < fbW; lx++ {
				rgb := fb.buf[srcRow+lx]
				r := (rgb >> 16) & 0xff
				g := (rgb >> 8) & 0xff
				b := rgb & 0xff
				val := uint32(0xff000000) | (r << rOff) | (g << gOff) | (b << bOff)
				dst[dstOff] = byte(val)
				dst[dstOff+1] = byte(val >> 8)
				dst[dstOff+2] = byte(val >> 16)
				dst[dstOff+3] = byte(val >> 24)
				dstOff += fb.stride
			}
		}
	} else {
		for ly := 0; ly < fbH; ly++ {
			px := physW - 1 - ly
			srcRow := ly * fbW
			dstOff := px * 2
			for lx := 0; lx < fbW; lx++ {
				rgb := fb.buf[srcRow+lx]
				r := uint16((rgb >> 16) & 0xff)
				g := uint16((rgb >> 8) & 0xff)
				b := uint16(rgb & 0xff)
				pxVal := ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
				dst[dstOff] = byte(pxVal)
				dst[dstOff+1] = byte(pxVal >> 8)
				dstOff += fb.stride
			}
		}
	}

	// yoffset is at byte offset 20 in struct fb_var_screeninfo
	binary.LittleEndian.PutUint32(fb.vinfo[20:24], uint32(fb.page*physH))
	_ = ioctl(fb.file.Fd(), fbiopanDisplay, uintptr(unsafe.Pointer(&fb.vinfo[0])))
	fb.page ^= 1
}

var font5x7 = map[rune][7]uint8{
	'A': {0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11},
	'B': {0x1E, 0x11, 0x11, 0x1E, 0x11, 0x11, 0x1E},
	'C': {0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E},
	'D': {0x1C, 0x12, 0x11, 0x11, 0x11, 0x12, 0x1C},
	'E': {0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x1F},
	'F': {0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10},
	'G': {0x0E, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0F},
	'H': {0x11, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11},
	'I': {0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E},
	'J': {0x07, 0x02, 0x02, 0x02, 0x02, 0x12, 0x0C},
	'K': {0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11},
	'L': {0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1F},
	'M': {0x11, 0x1B, 0x15, 0x15, 0x11, 0x11, 0x11},
	'N': {0x11, 0x19, 0x15, 0x13, 0x11, 0x11, 0x11},
	'O': {0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E},
	'P': {0x1E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x10},
	'Q': {0x0E, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0D},
	'R': {0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11},
	'S': {0x0F, 0x10, 0x10, 0x0E, 0x01, 0x01, 0x1E},
	'T': {0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04},
	'U': {0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E},
	'V': {0x11, 0x11, 0x11, 0x11, 0x11, 0x0A, 0x04},
	'W': {0x11, 0x11, 0x11, 0x15, 0x15, 0x1B, 0x11},
	'X': {0x11, 0x11, 0x0A, 0x04, 0x0A, 0x11, 0x11},
	'Y': {0x11, 0x11, 0x0A, 0x04, 0x04, 0x04, 0x04},
	'Z': {0x1F, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1F},
	'0': {0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E},
	'1': {0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E},
	'2': {0x0E, 0x11, 0x01, 0x06, 0x08, 0x10, 0x1F},
	'3': {0x1E, 0x01, 0x01, 0x0E, 0x01, 0x01, 0x1E},
	'4': {0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02},
	'5': {0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E},
	'6': {0x0E, 0x10, 0x1E, 0x11, 0x11, 0x11, 0x0E},
	'7': {0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08},
	'8': {0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E},
	'9': {0x0E, 0x11, 0x11, 0x0F, 0x01, 0x01, 0x0E},
	'%': {0x19, 0x19, 0x02, 0x04, 0x08, 0x13, 0x13},
	'.': {0x00, 0x00, 0x00, 0x00, 0x00, 0x0C, 0x0C},
	':': {0x00, 0x0C, 0x0C, 0x00, 0x0C, 0x0C, 0x00},
	'-': {0x00, 0x00, 0x00, 0x1F, 0x00, 0x00, 0x00},
	'/': {0x01, 0x02, 0x02, 0x04, 0x08, 0x08, 0x10},
	'?': {0x0E, 0x11, 0x01, 0x06, 0x04, 0x00, 0x04},
	'+': {0x00, 0x04, 0x04, 0x1F, 0x04, 0x04, 0x00},
	'$': {0x04, 0x0F, 0x14, 0x0E, 0x05, 0x1E, 0x04},
	'°': {0x06, 0x09, 0x09, 0x06, 0x00, 0x00, 0x00},
	' ': {0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00},
}

func (fb *Framebuffer) DrawTextAtCenter(text string, cx, cy, scale int, c uint32) {
	runes := []rune(strings.ToUpper(text))
	charW := 6 * scale
	totalW := len(runes)*charW - scale
	startX := cx - totalW/2
	startY := cy - (7*scale)/2

	for idx, ch := range runes {
		glyph, ok := font5x7[ch]
		if !ok {
			continue
		}
		gx := startX + idx*charW
		for row := 0; row < 7; row++ {
			bits := glyph[row]
			for col := 0; col < 5; col++ {
				if (bits>>(4-col))&1 == 1 {
					fb.FillRect(gx+col*scale, startY+row*scale, scale, scale, c)
				}
			}
		}
	}
}

func (fb *Framebuffer) DrawTextCentered(text string, cy, scale int, c uint32) {
	fb.DrawTextAtCenter(text, fbW/2, cy, scale, c)
}

func (fb *Framebuffer) DrawTextLeft(text string, x, y, scale int, c uint32) {
	runes := []rune(strings.ToUpper(text))
	charW := 6 * scale
	for idx, ch := range runes {
		glyph, ok := font5x7[ch]
		if !ok {
			continue
		}
		gx := x + idx*charW
		for row := 0; row < 7; row++ {
			bits := glyph[row]
			for col := 0; col < 5; col++ {
				if (bits>>(4-col))&1 == 1 {
					fb.FillRect(gx+col*scale, y+row*scale, scale, scale, c)
				}
			}
		}
	}
}

func (fb *Framebuffer) drawWeatherIcon(cx, cy int, icon string, t float64) {
	sunCol := rgb565(251, 191, 36)
	cloudCol := rgb565(203, 213, 225)
	rainCol := rgb565(56, 189, 248)
	fogCol := rgb565(148, 163, 184)

	drawSun := func(sx, sy, r int) {
		fb.FillCircle(sx, sy, r, sunCol)
		for i := 0; i < 8; i++ {
			ang := float64(i)*math.Pi/4.0 + t*0.3
			rx := sx + int(math.Cos(ang)*float64(r+10))
			ry := sy + int(math.Sin(ang)*float64(r+10))
			fb.FillCircle(rx, ry, 3, sunCol)
		}
	}
	drawCloud := func(x, y int, col uint32) {
		fb.FillCircle(x-16, y+6, 14, col)
		fb.FillCircle(x, y-4, 18, col)
		fb.FillCircle(x+18, y+6, 14, col)
		fb.FillRoundRect(x-28, y+4, 58, 16, 8, col)
	}

	switch icon {
	case "sun":
		drawSun(cx, cy, 18)
	case "partly":
		drawSun(cx-12, cy-10, 13)
		drawCloud(cx+6, cy+8, cloudCol)
	case "cloud":
		drawCloud(cx, cy+2, cloudCol)
	case "rain":
		drawCloud(cx, cy-6, cloudCol)
		off := int(math.Mod(t*18.0, 8.0))
		for i := -1; i <= 1; i++ {
			fb.FillRoundRect(cx+i*14-2, cy+16+off/2, 4, 12, 2, rainCol)
		}
	case "snow":
		drawCloud(cx, cy-6, cloudCol)
		for i := -1; i <= 1; i++ {
			fb.FillCircle(cx+i*14, cy+20, 4, rgb565(224, 242, 254))
		}
	case "storm":
		drawCloud(cx, cy-8, rgb565(148, 163, 184))
		fb.FillRect(cx-2, cy+10, 6, 10, sunCol)
		fb.FillRect(cx-6, cy+18, 10, 6, sunCol)
		fb.FillRect(cx-2, cy+24, 6, 8, sunCol)
	case "fog":
		for i := 0; i < 3; i++ {
			fb.FillRoundRect(cx-26+i*4, cy-12+i*14, 52-i*6, 6, 3, fogCol)
		}
	default:
		fb.FillCircle(cx, cy, 24, rgb565(30, 41, 59))
		fb.DrawTextLeft("?", cx-10, cy-14, 4, rgb565(148, 163, 184))
	}
}

func metricColor(pct int) uint32 {
	if pct >= 85 {
		return rgb565(248, 113, 113) // coral red
	}
	if pct >= 60 {
		return rgb565(251, 191, 36) // amber
	}
	return rgb565(52, 211, 153) // mint green
}

func (fb *Framebuffer) drawMetricCard(x, y, w, h int, label string, pct int) {
	if pct < 0 {
		pct = 0
	}
	if pct > 100 {
		pct = 100
	}
	cardBg := rgb565(18, 26, 46)
	trackBg := rgb565(30, 41, 59)
	col := metricColor(pct)

	fb.FillRoundRect(x, y, w, h, 16, cardBg)
	fb.DrawTextLeft(label, x+18, y+16, 3, rgb565(148, 163, 184))

	valText := fmt.Sprintf("%d%%", pct)
	fb.DrawTextLeft(valText, x+120, y+12, 4, col)

	barX := x + 18
	barY := y + h - 24
	barW := w - 36
	barH := 12
	fb.FillRoundRect(barX, barY, barW, barH, 6, trackBg)
	fillW := barW * pct / 100
	if pct > 0 && fillW < 12 {
		fillW = 12
	}
	if fillW > 0 {
		fb.FillRoundRect(barX, barY, fillW, barH, 6, col)
	}
}

func (fb *Framebuffer) renderIdleDashboard(st UIState, t float64) {
	cardBg := rgb565(18, 26, 46)
	d := st.Dashboard

	// --- Left Hero Card: Large Clock + Date/Weekday (x=28..452, y=62..236) ---
	fb.FillRoundRect(28, 62, 424, 174, 22, cardBg)
	clockStr := d.Time
	if clockStr == "" {
		clockStr = "--:--"
	}
	if int(t)%2 == 1 && len(clockStr) == 5 && clockStr[2] == ':' {
		clockStr = clockStr[:2] + " " + clockStr[3:]
	}
	fb.DrawTextLeft(clockStr, 66, 90, 12, rgb565(241, 245, 249))

	dateLine := "SYNCING TIME..."
	if d.Date != "" {
		dateLine = fmt.Sprintf("%s  %s", d.Date, d.Weekday)
	}
	fb.DrawTextLeft(dateLine, 68, 194, 3, rgb565(56, 189, 248))

	// --- Right Hero Card: Weather (x=468..772, y=62..236) ---
	fb.FillRoundRect(468, 62, 304, 174, 22, cardBg)
	icon := d.Icon
	if icon == "" {
		icon = "unknown"
	}
	fb.drawWeatherIcon(526, 120, icon, t)

	tempStr := "--°C"
	if d.Temp != "" && d.Temp != "--" {
		tempStr = d.Temp + "°C"
	}
	fb.DrawTextLeft(tempStr, 586, 88, 6, rgb565(248, 250, 252))
	if d.Range != "" {
		fb.DrawTextLeft(d.Range, 588, 142, 2, rgb565(148, 163, 184))
	}

	cityLabel := d.City
	if cityLabel == "" {
		cityLabel = "NO CITY"
	}
	fb.DrawTextLeft(cityLabel, 492, 174, 3, rgb565(56, 189, 248))
	condLabel := d.Cond
	if condLabel == "" {
		condLabel = "SAY YOUR CITY"
	}
	fb.DrawTextLeft(condLabel, 492, 206, 2, rgb565(203, 213, 225))

	// --- Server Metrics Row: CPU / MEM / DISK (y=248..338, compact h=90) ---
	fb.drawMetricCard(28, 248, 238, 90, "CPU", d.CPU)
	fb.drawMetricCard(281, 248, 238, 90, "MEM", d.Mem)
	fb.drawMetricCard(534, 248, 238, 90, "DISK", d.Disk)

	// --- AI Usage / Balance Bar (y=348..392, w=744, h=44) ---
	fb.FillRoundRect(28, 348, 744, 44, 14, cardBg)
	fb.DrawTextLeft("AI", 48, 362, 2, rgb565(56, 189, 248))
	usageText := d.Usage
	if usageText == "" {
		usageText = "LOADING USAGE..."
	}
	if len(usageText) > 54 {
		usageText = usageText[:54]
	}
	fb.DrawTextLeft(usageText, 92, 362, 2, rgb565(226, 232, 240))

	// --- Bottom Touch Hint Pill ---
	fb.FillRoundRect(240, 404, 320, 52, 26, rgb565(20, 29, 48))
	fb.DrawTextCentered("TAP TO TALK", 430, 3, rgb565(226, 232, 240))
}

type DashboardInfo struct {
	Ready   bool
	Time    string
	Date    string
	Weekday string
	City    string
	Temp    string
	Range   string
	Cond    string
	Icon    string
	CPU     int
	Mem     int
	Disk    int
	Usage   string
}

type UIState struct {
	Mode      string // "disconnected", "select", "idle", "listening", "thinking", "speaking", "game"
	Backend   string
	Connected bool
	Level     float64 // 0..1 audio energy
	Battery   int
	Charging  bool
	VolumePct int
	Dashboard DashboardInfo
}

func ReadBatteryInfo() (int, bool) {
	capBytes, err := os.ReadFile("/sys/class/power_supply/battery/capacity")
	pct := 100
	if err == nil {
		if v, err := strconv.Atoi(strings.TrimSpace(string(capBytes))); err == nil {
			pct = v
		}
	}
	stBytes, err := os.ReadFile("/sys/class/power_supply/battery/status")
	charging := err == nil && strings.Contains(strings.ToLower(string(stBytes)), "charg")
	return pct, charging
}

func (fb *Framebuffer) RenderFace(st UIState, t float64) {
	bg := rgb565(10, 14, 26)
	fb.Clear(bg)

	// --- Top Status Bar (800px wide) ---
	dotColor := rgb565(239, 68, 68)
	connLabel := "OFFLINE"
	if st.Connected {
		dotColor = rgb565(52, 211, 153)
		if st.Backend == "deepseek" {
			connLabel = "ONLINE - DEEPSEEK"
		} else {
			connLabel = "ONLINE"
		}
	}
	fb.FillCircle(36, 32, 8, dotColor)
	fb.DrawTextLeft(connLabel, 56, 22, 3, rgb565(148, 163, 184))

	// Volume & Battery badges (top right)
	volText := fmt.Sprintf("VOL %d%%", st.VolumePct)
	fb.DrawTextLeft(volText, fbW-290, 22, 3, rgb565(148, 163, 184))

	batText := fmt.Sprintf("%d%%", st.Battery)
	batColor := rgb565(148, 163, 184)
	if st.Charging {
		batColor = rgb565(52, 211, 153)
	} else if st.Battery <= 20 {
		batColor = rgb565(239, 68, 68)
	}
	fb.DrawTextLeft(batText, fbW-110, 22, 3, batColor)

	// In idle (TAP TO TALK) mode, show the full-screen desktop dashboard (clock/weather/server stats)
	if st.Mode == "idle" {
		fb.renderIdleDashboard(st, t)
		fb.Present()
		return
	}

	// --- Expressive Landscape Robot Eyes (800x480) ---
	var eyeColor uint32
	var hint string
	switch st.Mode {
	case "listening":
		eyeColor = rgb565(52, 211, 153) // bright mint
		hint = "LISTENING"
	case "thinking":
		eyeColor = rgb565(251, 191, 36) // warm amber
		hint = "THINKING"
	case "speaking":
		eyeColor = rgb565(96, 165, 250) // vibrant sky blue
		hint = "TAP TO STOP"
	case "idle":
		eyeColor = rgb565(56, 189, 248) // calm cyan
		hint = "TAP TO TALK"
	default:
		eyeColor = rgb565(100, 116, 139) // slate
		hint = "CONNECTING"
	}

	eyeW := 168
	eyeH := 156
	eyeY := 102
	leftX := 156
	rightX := fbW - 156 - eyeW

	// Subtle vertical breathing
	breath := int(math.Sin(t*2.0) * 5.0)
	eyeY += breath

	// Periodic natural blink in idle/listening
	blinkPhase := math.Mod(t, 4.2)
	if (st.Mode == "idle" || st.Mode == "listening") && blinkPhase > 4.02 {
		eyeH = 18
		eyeY += 69
	}

	// Thinking gaze shift
	gazeX := 0
	if st.Mode == "thinking" {
		gazeX = int(math.Sin(t*3.2) * 28.0)
		eyeH = 136
		eyeY += 10
	}

	// Speaking dynamic bounce
	if st.Mode == "speaking" {
		boost := int(st.Level * 24.0)
		eyeH = 148 + boost
		eyeY -= boost / 2
	}

	fb.FillRoundRect(leftX+gazeX, eyeY, eyeW, eyeH, 44, eyeColor)
	fb.FillRoundRect(rightX+gazeX, eyeY, eyeW, eyeH, 44, eyeColor)

	// Eye specular highlight when open
	if eyeH > 40 {
		hl := rgb565(224, 242, 254)
		fb.FillCircle(leftX+gazeX+44, eyeY+38, 16, hl)
		fb.FillCircle(rightX+gazeX+44, eyeY+38, 16, hl)
	}

	// --- Mouth / Activity Area (y=295..375) ---
	switch st.Mode {
	case "listening":
		barCount := 9
		barW := 22
		gap := 16
		totalW := barCount*barW + (barCount-1)*gap
		startX := (fbW - totalW) / 2
		for i := 0; i < barCount; i++ {
			wave := 0.5 + 0.5*math.Sin(t*7.0+float64(i)*0.8)
			amp := st.Level*68.0 + 14.0*wave
			h := int(14.0 + amp)
			if h > 76 {
				h = 76
			}
			fb.FillRoundRect(startX+i*(barW+gap), 336-h/2, barW, h, 9, eyeColor)
		}
	case "thinking":
		for i := 0; i < 3; i++ {
			pulse := 0.5 + 0.5*math.Sin(t*6.0-float64(i)*1.1)
			r := 11 + int(pulse*9.0)
			fb.FillCircle(340+i*60, 336, r, eyeColor)
		}
	case "speaking":
		barCount := 11
		barW := 20
		gap := 14
		totalW := barCount*barW + (barCount-1)*gap
		startX := (fbW - totalW) / 2
		for i := 0; i < barCount; i++ {
			centerWeight := 1.0 - math.Abs(float64(i)-5.0)/6.0
			wave := 0.4 + 0.6*math.Abs(math.Sin(t*10.0+float64(i)*0.7))
			h := int(12.0 + (st.Level*76.0+12.0)*centerWeight*wave)
			if h > 82 {
				h = 82
			}
			fb.FillRoundRect(startX+i*(barW+gap), 336-h/2, barW, h, 9, eyeColor)
		}
	default:
		fb.FillRoundRect(340, 330, 120, 12, 6, rgb565(30, 58, 95))
	}

	// --- Bottom Touch Hint Pill ---
	pillColor := rgb565(20, 29, 48)
	fb.FillRoundRect(240, 404, 320, 52, 26, pillColor)
	fb.DrawTextCentered(hint, 430, 3, rgb565(226, 232, 240))

	fb.Present()
}

// RenderJPEG decodes a JPEG frame from the server and blits it onto the 800x480 logical backbuffer.
func (fb *Framebuffer) RenderJPEG(jpg []byte) bool {
	img, err := jpeg.Decode(bytes.NewReader(jpg))
	if err != nil {
		return false
	}
	b := img.Bounds()
	srcW, srcH := b.Dx(), b.Dy()
	if srcW <= 0 || srcH <= 0 {
		return false
	}

	// Fast path for YCbCr (standard JPEG output) matching 800x480
	if yc, ok := img.(*image.YCbCr); ok {
		for y := 0; y < fbH; y++ {
			sy := b.Min.Y + y*srcH/fbH
			rowOff := y * fbW
			for x := 0; x < fbW; x++ {
				sx := b.Min.X + x*srcW/fbW
				yi := yc.YOffset(sx, sy)
				ci := yc.COffset(sx, sy)
				yy := int32(yc.Y[yi]) * 0x10101
				cb := int32(yc.Cb[ci]) - 128
				cr := int32(yc.Cr[ci]) - 128
				r := (yy + 91881*cr) >> 16
				g := (yy - 22554*cb - 46802*cr) >> 16
				bl := (yy + 116130*cb) >> 16
				if r < 0 {
					r = 0
				} else if r > 255 {
					r = 255
				}
				if g < 0 {
					g = 0
				} else if g > 255 {
					g = 255
				}
				if bl < 0 {
					bl = 0
				} else if bl > 255 {
					bl = 255
				}
				fb.buf[rowOff+x] = (uint32(r) << 16) | (uint32(g) << 8) | uint32(bl)
			}
		}
	} else {
		for y := 0; y < fbH; y++ {
			sy := b.Min.Y + y*srcH/fbH
			rowOff := y * fbW
			for x := 0; x < fbW; x++ {
				sx := b.Min.X + x*srcW/fbW
				r, g, bl, _ := img.At(sx, sy).RGBA()
				fb.buf[rowOff+x] = ((r >> 8) << 16) | ((g >> 8) << 8) | (bl >> 8)
			}
		}
	}
	fb.Present()
	return true
}

func (fb *Framebuffer) RenderGameLoading(t float64) {
	fb.Clear(rgb565(13, 21, 18))
	fb.DrawTextCentered("LIUXIAOYAN ACTION", 190, 4, rgb565(147, 249, 173))
	fb.DrawTextCentered("LOADING GAME STREAM...", 255, 3, rgb565(189, 214, 197))
	for i := 0; i < 3; i++ {
		pulse := 0.5 + 0.5*math.Sin(t*6.0-float64(i)*1.1)
		r := 10 + int(pulse*8.0)
		fb.FillCircle(350+i*50, 320, r, rgb565(130, 255, 170))
	}
	fb.Present()
}

func RunUILoop(getState func() UIState, frameCh <-chan []byte) {
	fb, err := OpenFramebuffer("/dev/fb0")
	if err != nil {
		fmt.Printf("[UI] Failed to open /dev/fb0: %v\n", err)
		return
	}
	defer fb.Close()

	ticker := time.NewTicker(40 * time.Millisecond) // ~25 fps
	defer ticker.Stop()

	start := time.Now()
	batPct, batChg := ReadBatteryInfo()
	lastBat := time.Now()
	gotGameFrame := false

	for {
		select {
		case jpg := <-frameCh:
			// Drain any queued older frames so we always render the freshest one
			for {
				select {
				case newer := <-frameCh:
					jpg = newer
				default:
					goto drawNow
				}
			}
		drawNow:
			st := getState()
			if st.Mode == "game" && len(jpg) > 0 {
				if fb.RenderJPEG(jpg) {
					gotGameFrame = true
				}
			}
		case <-ticker.C:
			if time.Since(lastBat) > 15*time.Second {
				batPct, batChg = ReadBatteryInfo()
				lastBat = time.Now()
			}
			st := getState()
			if st.Mode == "game" {
				if !gotGameFrame {
					fb.RenderGameLoading(time.Since(start).Seconds())
				}
				continue
			}
			gotGameFrame = false
			st.Battery = batPct
			st.Charging = batChg
			fb.RenderFace(st, time.Since(start).Seconds())
		}
	}
}
