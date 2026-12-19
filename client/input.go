package main

import (
	"encoding/binary"
	"fmt"
	"os"
	"os/exec"
	"syscall"
	"time"
	"unsafe"
)

type inputAbsInfo struct {
	Value      int32
	Minimum    int32
	Maximum    int32
	Fuzz       int32
	Flat       int32
	Resolution int32
}

func getAbsMax(fd uintptr, code uint32) int {
	// EVIOCGABS(abs) = _IOR('E', 0x40 + abs, struct input_absinfo [24 bytes])
	req := uintptr((2 << 30) | (24 << 16) | ('E' << 8) | (0x40 + code))
	var info inputAbsInfo
	_, _, errno := syscall.Syscall(syscall.SYS_IOCTL, fd, req, uintptr(unsafe.Pointer(&info)))
	if errno != 0 || info.Maximum <= 0 {
		return 0
	}
	return int(info.Maximum)
}

const (
	evSyn         = 0x00
	evKey         = 0x01
	evAbs         = 0x03
	keyA          = 30
	keyHome       = 102
	keyVolumeDown = 114
	keyVolumeUp   = 115
	keyPower      = 116
	keyRecord     = 167
	btnTouch      = 0x14a // 330
	absX          = 0x00
	absY          = 0x01
	absMtPosX     = 0x35 // 53
	absMtPosY     = 0x36 // 54
	absMtTrack    = 0x39 // 57
)

type InputEvent struct {
	Source string // "touch", "power", "vol_up", "vol_down", "home", "record"
	X      int    // logical landscape X (0..800) when Source == "touch"
	Y      int    // logical landscape Y (0..480) when Source == "touch"
}

// StartInputListeners monitors Goodix touchscreen (/dev/input/event2) and power button (/dev/input/event0).
func StartInputListeners(out chan<- InputEvent) {
	go listenTouch("/dev/input/event2", out)
	go listenPower("/dev/input/event0", out)
}

func wakeBacklight() {
	_ = os.WriteFile("/sys/class/graphics/fb0/blank", []byte("0"), 0644)
	_ = os.WriteFile("/sys/class/backlight/owl_backlight/bl_power", []byte("0"), 0644)
	_ = os.WriteFile("/sys/class/backlight/owl_backlight/brightness", []byte("600"), 0644)
	_ = os.WriteFile("/sys/class/input/input2/bl_onoff", []byte("1"), 0644)
}

func listenTouch(dev string, out chan<- InputEvent) {
	f, err := os.Open(dev)
	if err != nil {
		return
	}
	defer f.Close()

	maxX := getAbsMax(f.Fd(), absMtPosX)
	maxY := getAbsMax(f.Fd(), absMtPosY)
	if maxX == 0 {
		maxX = getAbsMax(f.Fd(), absX)
	}
	if maxY == 0 {
		maxY = getAbsMax(f.Fd(), absY)
	}
	if maxX == 0 {
		maxX = 800
	}
	if maxY == 0 {
		maxY = 480
	}
	fmt.Printf("[INPUT] touchscreen %s abs range: X=0..%d Y=0..%d\n", dev, maxX, maxY)

	var buf [16]byte // 32-bit ARM input_event = 16 bytes
	touchDown := false
	lastTap := time.Time{}
	rawX, rawY := maxX/2, maxY/2

	emitTouch := func() {
		if time.Since(lastTap) > 120*time.Millisecond {
			lastTap = time.Now()
			wakeBacklight()
			var lx, ly int
			if maxX >= maxY {
				// Touchscreen driver already reports landscape X (0..maxX) and Y (0..maxY)
				lx = rawX * 800 / maxX
				ly = rawY * 480 / maxY
			} else {
				// Portrait touchscreen mounted 90 deg CCW -> rotate to 800x480 landscape
				lx = rawY * 800 / maxY
				ly = (maxX - 1 - rawX) * 480 / maxX
			}
			if lx < 0 {
				lx = 0
			} else if lx > 799 {
				lx = 799
			}
			if ly < 0 {
				ly = 0
			} else if ly > 479 {
				ly = 479
			}
			fmt.Printf("[TOUCH] raw=(%d,%d) -> logical=(%d,%d)\n", rawX, rawY, lx, ly)
			select {
			case out <- InputEvent{Source: "touch", X: lx, Y: ly}:
			default:
			}
		}
	}

	for {
		n, err := f.Read(buf[:])
		if err != nil || n < 16 {
			time.Sleep(100 * time.Millisecond)
			continue
		}
		evType := binary.LittleEndian.Uint16(buf[8:10])
		code := binary.LittleEndian.Uint16(buf[10:12])
		val := int32(binary.LittleEndian.Uint32(buf[12:16]))

		if evType == evKey {
			switch code {
			case btnTouch:
				if val == 1 {
					touchDown = true
				} else if val == 0 && touchDown {
					touchDown = false
					emitTouch()
				}
			case keyVolumeUp:
				if val == 1 {
					wakeBacklight()
					select {
					case out <- InputEvent{Source: "vol_up"}:
					default:
					}
				}
			case keyVolumeDown:
				if val == 1 {
					wakeBacklight()
					select {
					case out <- InputEvent{Source: "vol_down"}:
					default:
					}
				}
			case keyHome:
				if val == 1 {
					wakeBacklight()
					select {
					case out <- InputEvent{Source: "home"}:
					default:
					}
				}
			case keyRecord, keyA:
				if val == 1 {
					wakeBacklight()
					select {
					case out <- InputEvent{Source: "record"}:
					default:
					}
				}
			}
		} else if evType == evAbs {
			switch code {
			case absMtPosX, absX:
				rawX = int(val)
			case absMtPosY, absY:
				rawY = int(val)
			case absMtTrack:
				if val >= 0 {
					touchDown = true
				} else if val == -1 && touchDown {
					touchDown = false
					emitTouch()
				}
			}
		}
	}
}

func listenPower(dev string, out chan<- InputEvent) {
	f, err := os.Open(dev)
	if err != nil {
		return
	}
	defer f.Close()

	var buf [16]byte
	var downAt time.Time
	isDown := false
	var holdCancel chan struct{}

	for {
		n, err := f.Read(buf[:])
		if err != nil || n < 16 {
			time.Sleep(100 * time.Millisecond)
			continue
		}
		evType := binary.LittleEndian.Uint16(buf[8:10])
		code := binary.LittleEndian.Uint16(buf[10:12])
		val := int32(binary.LittleEndian.Uint32(buf[12:16]))

		if evType == evKey && code == keyPower {
			if val == 1 && !isDown {
				isDown = true
				downAt = time.Now()
				ch := make(chan struct{})
				holdCancel = ch
				go func() {
					select {
					case <-time.After(3 * time.Second):
						fmt.Println("[PWR] Power button held 3s -> safe poweroff")
						_ = exec.Command("sync").Run()
						_ = exec.Command("poweroff").Run()
					case <-ch:
					}
				}()
			} else if val == 0 && isDown {
				isDown = false
				if holdCancel != nil {
					close(holdCancel)
					holdCancel = nil
				}
				// Short press (< 1.5s) switches AI backend
				if time.Since(downAt) < 1500*time.Millisecond {
					wakeBacklight()
					select {
					case out <- InputEvent{Source: "power"}:
					default:
					}
				}
			}
		}
	}
}
