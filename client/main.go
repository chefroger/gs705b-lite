package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"math"
	"math/rand"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strconv"
	"sync"
	"syscall"
	"time"
)

const (
	maxVolume  = 40 // Hardware DAC PA maximum.
	bootVolume = maxVolume / 2
)

type ServerMsg struct {
	Type         string `json:"type"`
	State        string `json:"state"`
	Text         string `json:"text"`
	Time         string `json:"time"`
	Date         string `json:"date"`
	Weekday      string `json:"weekday"`
	City         string `json:"city"`
	Temp         string `json:"temp"`
	Range        string `json:"range"`
	Cond         string `json:"cond"`
	Icon         string `json:"icon"`
	CPU          int    `json:"cpu"`
	Mem          int    `json:"mem"`
	Disk         int    `json:"disk"`
	Usage        string `json:"usage"`
	VocabEnabled bool   `json:"vocab_enabled"`
	WakeEnabled  bool   `json:"wake_enabled"`
	RetrySeconds int    `json:"retry_seconds"`
}

type App struct {
	serverURL string
	cloud     *CloudConfig

	mu              sync.Mutex
	ws              *WSConn
	connected       bool
	mode            string // "disconnected", "select", "idle", "listening", "thinking", "speaking", "game"
	selectedBackend string // Empty until the user selects a backend in the full build.
	vocabAvailable  bool
	wakeAvailable   bool
	wakeMuted       bool
	wakeMuteFile    string
	wakeQuietUntil  time.Time
	wakePausedUntil time.Time
	audioLevel      float64
	volume          int // 0..40 (hardware DAC PA Volume)
	lastActive      time.Time
	playCancel      uint64
	dashboard       DashboardInfo
	face            expression
	previousFace    expression
	faceStarted     time.Time
	previousFaceAge float64
	faceContext     expression
	faceRequested   bool
	demoStarted     time.Time
	miniGame        miniGame
	reminders       *reminderStore
	reminderCh      chan []byte

	playCh    chan playChunk
	captureCh chan []byte
	wakeCh    chan []byte
	inputCh   chan InputEvent
	frameCh   chan []byte
}

type playChunk struct {
	gen  uint64
	data []byte // 16kHz S16_LE mono; nil means audio_end marker
}

func NewApp(serverURL string) *App {
	return &App{
		serverURL:  serverURL,
		mode:       "disconnected",
		volume:     bootVolume,
		lastActive: time.Now(),
		playCh:     make(chan playChunk, 1024),
		captureCh:  make(chan []byte, 32),
		wakeCh:     make(chan []byte, 1),
		reminderCh: make(chan []byte, 1),
		inputCh:    make(chan InputEvent, 8),
		frameCh:    make(chan []byte, 2),
	}
}

func (a *App) getUIState() UIState {
	a.mu.Lock()
	defer a.mu.Unlock()
	now := time.Now()
	index, demoAge, demo := demoFrame(now.Sub(a.demoStarted))
	mood, age := a.face, now.Sub(a.faceStarted).Seconds()
	previous, previousAge := a.previousFace, a.previousFaceAge
	if a.faceStarted.IsZero() {
		age = 1
	}
	if a.mode == "listening" && mood == waking && age >= 1 {
		mood, age, previous, previousAge = attentive, age-1, waking, 1
	}
	if demo {
		mood, age = demoExpressions[index], demoAge
	}
	return UIState{
		Expression: mood, ExpressionAge: age, PreviousExpression: previous, PreviousExpressionAge: previousAge,
		Demo: demo, DemoIndex: index, IdleResting: now.Sub(a.lastActive) >= 90*time.Second,
		Mode:          a.mode,
		Backend:       a.selectedBackend,
		Connected:     a.connected,
		Level:         a.audioLevel,
		VolumePct:     a.volume * 100 / maxVolume,
		Dashboard:     a.dashboard,
		WakeAvailable: a.wakeAvailable,
		WakeMuted:     a.wakeMuted,
		WakePaused:    now.Before(a.wakePausedUntil),
		Reminders:     a.reminders.summary(),
		MiniGame:      a.miniGame,
	}
}

func (a *App) adjustVolume(delta int) {
	a.mu.Lock()
	v := min(maxVolume, max(0, a.volume+delta))
	a.volume = v
	a.mu.Unlock()
	fmt.Printf("[VOL] DAC PA Volume -> %d/%d (%d%%)\n", v, maxVolume, v*100/maxVolume)
	_ = exec.Command("tinymix", "15", strconv.Itoa(v)).Run()
}

func (a *App) setMode(mode string) {
	a.applyState(mode, "")
}

func (a *App) applyState(mode, text string) {
	a.mu.Lock()
	defer a.mu.Unlock()
	now := time.Now()
	previousMode := a.mode
	a.mode = mode
	a.lastActive = now
	if mode == "idle" || mode == "thinking" || mode == "disconnected" {
		a.audioLevel = 0
	}
	if mode != "idle" && mode != "disconnected" {
		a.demoStarted = time.Time{}
	}
	mood := neutral
	switch mode {
	case "listening":
		a.faceContext, a.faceRequested = neutral, false
		mood = attentive
		if previousMode == "listening" && a.face == waking {
			mood = waking
		}
	case "thinking":
		mood = curious
		if text == "正在识别..." {
			a.faceContext, a.faceRequested = neutral, false
		} else if requested, ok := requestedExpression(text); ok {
			a.faceContext, a.faceRequested = requested, true
			mood = requested
		} else if context, ok := matchEmotion(text, contextEmotions[:]); ok {
			a.faceContext = context
			switch context {
			case sad, scared, annoyed:
				mood = worried
			default:
				mood = context
			}
		}
	case "speaking":
		if a.faceRequested {
			mood = a.faceContext
		} else if response, ok := matchEmotion(text, responseEmotions[:]); ok {
			mood = response
		} else {
			switch a.faceContext {
			case sad, scared, worried, annoyed:
				mood = affectionate
			case happy:
				mood = happy
			}
		}
	case "disconnected":
		mood = sleeping
	}
	a.changeExpression(mood, now)
}

// The caller holds a.mu.
func (a *App) changeExpression(mood expression, now time.Time) {
	if a.face == mood {
		return
	}
	a.previousFace, a.previousFaceAge = a.face, min(5, now.Sub(a.faceStarted).Seconds())
	a.face, a.faceStarted = mood, now
}

func (a *App) sendJSON(v any) {
	b, err := json.Marshal(v)
	if err != nil {
		return
	}
	a.mu.Lock()
	ws := a.ws
	a.mu.Unlock()
	if ws != nil {
		_ = ws.WriteText(string(b))
	}
}

func (a *App) clearPlaybackQueue() {
	a.mu.Lock()
	a.playCancel++
	a.mu.Unlock()
	for {
		select {
		case <-a.playCh:
		default:
			return
		}
	}
}

func (a *App) runPlaybackLoop(pcmOut *ALSAPCM) {
	// Pre-buffer ~600ms (19200 bytes of 16kHz S16LE mono) at the start of each speaking
	// turn to absorb overseas WAN/TLS jitter and prevent ALSA buffer underruns.
	const prebufferTarget = 19200

	var prebuf [][]byte
	prebufBytes := 0
	var prebufGen uint64
	playingTurn := false

	playPCM := func(data []byte, gen uint64) bool {
		s32, meanSq := ConvertS16Mono16kToS32Stereo48k(data)
		rms := math.Sqrt(meanSq) * 3.0
		if rms > 1.0 {
			rms = 1.0
		}
		a.mu.Lock()
		if gen != a.playCancel {
			a.mu.Unlock()
			_ = pcmOut.Drop()
			_ = pcmOut.Prepare()
			return false
		}
		a.audioLevel = rms
		a.mu.Unlock()

		// Write in period-sized slices so interrupts take effect immediately (<20ms)
		framesPerSlice := 768
		bytesPerSlice := framesPerSlice * 8
		for off := 0; off < len(s32); off += bytesPerSlice {
			a.mu.Lock()
			cancelled := gen != a.playCancel
			a.mu.Unlock()
			if cancelled {
				_ = pcmOut.Drop()
				_ = pcmOut.Prepare()
				return false
			}
			end := off + bytesPerSlice
			if end > len(s32) {
				end = len(s32)
			}
			frames := uint32((end - off) / 8)
			if frames > 0 {
				_, _ = pcmOut.WriteFrames(s32[off:end], frames)
			}
		}
		return true
	}

	flushPrebuf := func(gen uint64) bool {
		for _, b := range prebuf {
			if !playPCM(b, gen) {
				prebuf = nil
				prebufBytes = 0
				playingTurn = false
				return false
			}
		}
		prebuf = nil
		prebufBytes = 0
		playingTurn = true
		return true
	}

	for {
		var chunk playChunk
		select {
		case tone := <-a.reminderCh:
			if a.reminders.summary().Due == 0 {
				continue
			}
			a.mu.Lock()
			gen := a.playCancel
			a.mu.Unlock()
			if playPCM(tone, gen) && !playingTurn {
				_ = pcmOut.Drain()
				_ = pcmOut.Prepare()
			}
			continue
		case chunk = <-a.playCh:
		}
		a.mu.Lock()
		curGen := a.playCancel
		a.mu.Unlock()
		if chunk.gen != curGen {
			if prebufGen != curGen {
				prebuf = nil
				prebufBytes = 0
				playingTurn = false
			}
			continue
		}
		if chunk.gen != prebufGen {
			prebuf = nil
			prebufBytes = 0
			prebufGen = chunk.gen
			playingTurn = false
		}

		if chunk.data == nil {
			// End of TTS stream: flush any short pre-buffered audio before draining
			if !playingTurn && len(prebuf) > 0 {
				flushPrebuf(chunk.gen)
			}
			playingTurn = false
			prebuf = nil
			prebufBytes = 0

			_ = pcmOut.Drain()
			_ = pcmOut.Prepare()
			a.mu.Lock()
			stillValid := (chunk.gen == a.playCancel) && (a.mode == "speaking")
			a.audioLevel = 0
			a.mu.Unlock()
			if stillValid {
				a.sendJSON(map[string]string{"type": "playback_done"})
			}
			continue
		}

		if !playingTurn {
			a.mu.Lock()
			inGame := a.mode == "game"
			a.mu.Unlock()
			target := prebufferTarget
			if inGame {
				target = 1600 // ~50ms low-latency audio buffer during game streaming
			}
			prebuf = append(prebuf, chunk.data)
			prebufBytes += len(chunk.data)
			if prebufBytes < target {
				continue
			}
			flushPrebuf(chunk.gen)
			continue
		}

		if !playPCM(chunk.data, chunk.gen) {
			playingTurn = false
		}
	}
}

func (a *App) wakeActive(now time.Time) bool {
	_, _, demo := demoFrame(now.Sub(a.demoStarted))
	return a.connected && a.mode == "idle" && !demo && a.miniGame.kind == noMiniGame && a.reminders.summary().Due == 0 && a.wakeAvailable && !a.wakeMuted &&
		!now.Before(a.wakePausedUntil) && !now.Before(a.wakeQuietUntil)
}

func (a *App) toggleWake() bool {
	a.mu.Lock()
	defer a.mu.Unlock()
	if !a.wakeAvailable {
		return false
	}
	var err error
	if a.wakeMuted {
		err = os.Remove(a.wakeMuteFile)
		if os.IsNotExist(err) {
			err = nil
		}
	} else {
		err = os.WriteFile(a.wakeMuteFile, []byte("disabled\n"), 0600)
	}
	if err != nil {
		fmt.Printf("[WAKE] Cannot change preference: %v\n", err)
		return true
	}
	a.wakeMuted = !a.wakeMuted
	return true
}

func (a *App) acceptWake() {
	a.mu.Lock()
	if !a.wakeActive(time.Now()) {
		a.mu.Unlock()
		return
	}
	a.mode = "listening"
	a.lastActive = time.Now()
	a.wakeQuietUntil = a.lastActive.Add(450 * time.Millisecond)
	a.changeExpression(waking, a.lastActive)
	generation := a.playCancel
	a.mu.Unlock()
	wakeBacklight()
	a.playCh <- playChunk{gen: generation, data: wakeChime()}
	a.playCh <- playChunk{gen: generation}
	a.sendJSON(map[string]any{"type": "start_listening", "via_wake": true})
}

func (a *App) runCaptureLoop(pcmIn *ALSAPCM) {
	const frames = 320       // 20ms at 16kHz
	const batchTarget = 3200 // 100ms at 16kHz S16LE mono (10 WS/TLS frames/sec instead of 50)
	raw := make([]byte, frames*8)
	mono := make([]byte, frames*2)
	batch := make([]byte, 0, batchTarget)
	var wake wakeDetector
	var nextProbe time.Time

	for {
		n, err := pcmIn.ReadFrames(raw, frames)
		if err != nil || n <= 0 {
			time.Sleep(20 * time.Millisecond)
			continue
		}

		now := time.Now()
		a.mu.Lock()
		listening := a.connected && a.mode == "listening" && !now.Before(a.wakeQuietUntil) && a.reminders.summary().Due == 0
		probe := a.wakeActive(now) && !now.Before(nextProbe)
		a.mu.Unlock()

		if !probe {
			wake.reset()
		}
		if !listening && !probe {
			batch = batch[:0]
			continue
		}

		meanSq := ConvertS32StereoToS16Mono(raw, n, mono)
		if probe {
			batch = batch[:0]
			if packet := wake.feed(mono[:n*2], math.Sqrt(meanSq)*32768); packet != nil {
				select {
				case a.wakeCh <- packet:
					nextProbe = now.Add(8 * time.Second)
				default:
				}
			}
			continue
		}
		rms := math.Sqrt(meanSq) * 4.0
		if rms > 1.0 {
			rms = 1.0
		}
		a.mu.Lock()
		if a.mode == "listening" {
			a.audioLevel = rms
		}
		a.mu.Unlock()

		batch = append(batch, mono[:n*2]...)
		if len(batch) >= batchTarget {
			pkt := make([]byte, len(batch))
			copy(pkt, batch)
			batch = batch[:0]
			select {
			case a.captureCh <- pkt:
			default:
				// Drop oldest packet if WAN uplink is momentarily congested so ALSA never stalls
				select {
				case <-a.captureCh:
				default:
				}
				select {
				case a.captureCh <- pkt:
				default:
				}
			}
		}
	}
}

func (a *App) runUplinkLoop() {
	for {
		var packet []byte
		var candidate bool
		select {
		case packet = <-a.captureCh:
		case packet = <-a.wakeCh:
			candidate = true
		}
		a.mu.Lock()
		now := time.Now()
		allowed := a.connected && a.mode == "listening" && !now.Before(a.wakeQuietUntil) && a.reminders.summary().Due == 0
		if candidate {
			allowed = a.wakeActive(now)
		}
		ws := a.ws
		a.mu.Unlock()
		if allowed && ws != nil {
			if err := ws.WriteBinary(packet); err != nil {
				time.Sleep(50 * time.Millisecond)
			}
		}
	}
}

func (a *App) runInputHandler(pcmOut *ALSAPCM) {
	for ev := range a.inputCh {
		fmt.Printf("[INPUT] %s (x=%d y=%d)\n", ev.Source, ev.X, ev.Y)

		if ev.Source == "touch" || ev.Source == "record" || ev.Source == "power" {
			dismissed, err := a.reminders.dismiss()
			if err != nil {
				fmt.Printf("[REMINDER] Could not dismiss: %v\n", err)
			}
			if dismissed {
				continue
			}
		}

		if ev.Source == "vol_up" {
			a.adjustVolume(4)
			continue
		}
		if ev.Source == "vol_down" {
			a.adjustVolume(-4)
			continue
		}

		a.mu.Lock()
		connected := a.connected
		mode := a.mode
		vocabAvailable := a.vocabAvailable
		if a.miniGame.kind != noMiniGame {
			switch ev.Source {
			case "touch":
				a.miniGame.touch(ev.X, ev.Y)
			case "record", "home", "power":
				a.miniGame = miniGame{}
			}
			a.mu.Unlock()
			continue
		}
		if ev.Source == "touch" {
			now := time.Now()
			_, _, demo := demoFrame(now.Sub(a.demoStarted))
			if demo {
				a.demoStarted = time.Time{}
				a.mu.Unlock()
				continue
			}
			if (mode == "idle" || mode == "disconnected") && miniGameButtonContains(ev.X, ev.Y) {
				a.miniGame = miniGame{kind: gameMenu}
				a.mu.Unlock()
				continue
			}
			if (mode == "idle" && demoButtonContains(ev.X, ev.Y)) ||
				(mode == "disconnected" && ev.X >= 190 && ev.X < 610 && ev.Y >= 404 && ev.Y < 456) {
				a.demoStarted = now
				a.mu.Unlock()
				continue
			}
		}
		a.mu.Unlock()
		if !connected {
			continue
		}

		if ev.Source == "power" && a.cloud != nil {
			ev.Source = "touch"
		}
		// Circle button opens the vocabulary trainer.
		if ev.Source == "home" {
			if mode != "game" && (a.cloud == nil || vocabAvailable) {
				fmt.Println("[GAME] Circle/HOME pressed -> entering Game Mode")
				a.clearPlaybackQueue()
				_ = pcmOut.Drop()
				_ = pcmOut.Prepare()
				a.setMode("game")
				a.sendJSON(map[string]string{"type": "start_game"})
			}
			continue
		}

		// Left-triangle button (RECORD/KEY_A) -> exit Game Mode back to AI voice assistant
		if ev.Source == "record" {
			if mode == "game" {
				fmt.Println("[GAME] Left-triangle pressed -> exiting Game Mode")
				a.clearPlaybackQueue()
				_ = pcmOut.Drop()
				_ = pcmOut.Prepare()
				a.setMode("idle")
				a.sendJSON(map[string]string{"type": "stop_game"})
			} else {
				a.clearPlaybackQueue()
				_ = pcmOut.Drop()
				_ = pcmOut.Prepare()
				a.setMode("idle")
				a.sendJSON(map[string]string{"type": "stop_listening"})
			}
			continue
		}

		// In Game Mode, forward screen touches directly to server Chromium
		if mode == "game" {
			if ev.Source == "touch" {
				a.sendJSON(map[string]any{
					"type": "game_touch",
					"x":    ev.X,
					"y":    ev.Y,
				})
			}
			continue
		}

		switch mode {
		case "idle":
			if ev.Source == "touch" && wakeButtonContains(ev.X, ev.Y) && a.toggleWake() {
				continue
			}
			a.setMode("listening")
			a.sendJSON(map[string]string{"type": "start_listening"})
		case "speaking", "thinking":
			// Instant interrupt!
			a.clearPlaybackQueue()
			_ = pcmOut.Drop()
			_ = pcmOut.Prepare()
			a.setMode("listening")
			a.sendJSON(map[string]string{"type": "interrupt"})
		case "listening":
			// Tap again while listening -> return to idle
			a.setMode("idle")
			a.sendJSON(map[string]string{"type": "stop_listening"})
		}
	}
}

func (a *App) runIdleTimeoutLoop() {
	ticker := time.NewTicker(5 * time.Second)
	defer ticker.Stop()
	for range ticker.C {
		a.mu.Lock()
		shouldSleep := a.connected && a.mode == "listening" && time.Since(a.lastActive) > 90*time.Second
		a.mu.Unlock()
		if shouldSleep {
			fmt.Println("[IDLE] Listening timeout -> returning to idle")
			a.setMode("idle")
			a.sendJSON(map[string]string{"type": "stop_listening"})
		}
	}
}

func (a *App) runWSLoop(pcmOut *ALSAPCM) {
	const firstDelay = 2 * time.Second
	const maxDelay = time.Minute
	delay := firstDelay
	pauseReconnect := func() {
		jitter := time.Duration(rand.Int63n(int64(delay/2) + 1))
		time.Sleep(delay/2 + jitter)
		delay = min(delay*2, maxDelay)
	}

	for {
		targetURL := a.serverURL
		localIP := getLocalIPv4()
		fmt.Printf("[WS] Connecting to %s ...\n", targetURL)
		ws, err := DialWS(targetURL, 5*time.Second, a.cloud)
		if err != nil {
			fmt.Printf("[WS] Connect failed: %v\n", err)
			a.mu.Lock()
			a.connected = false
			a.ws = nil
			a.mode = "disconnected"
			a.changeExpression(sleeping, time.Now())
			a.mu.Unlock()
			pauseReconnect()
			continue
		}

		connectedAt := time.Now()
		fmt.Println("[WS] Connected!")
		a.mu.Lock()
		a.ws = ws
		a.connected = true
		a.vocabAvailable = false
		a.wakeAvailable = false
		a.mode = "idle"
		a.changeExpression(neutral, time.Now())
		a.mu.Unlock()

		a.sendJSON(map[string]any{"type": "hello", "device": "gs705b", "ip": localIP, "wake_supported": true, "reminders_supported": a.reminders != nil, "agenda_supported": a.reminders != nil})

		for {
			op, payload, err := ws.ReadMessage()
			if err != nil {
				fmt.Printf("[WS] Disconnected: %v\n", err)
				break
			}
			if op == wsOpBinary {
				// Video frame magic header: "GIMG" + JPEG bytes
				if len(payload) > 6 && payload[0] == 'G' && payload[1] == 'I' && payload[2] == 'M' && payload[3] == 'G' {
					jpg := make([]byte, len(payload)-4)
					copy(jpg, payload[4:])
					select {
					case a.frameCh <- jpg:
					default:
						select {
						case <-a.frameCh:
						default:
						}
						select {
						case a.frameCh <- jpg:
						default:
						}
					}
					continue
				}
				a.mu.Lock()
				gen := a.playCancel
				a.lastActive = time.Now()
				a.mu.Unlock()
				a.playCh <- playChunk{gen: gen, data: payload}
				continue
			}
			if op == wsOpText {
				var msg ServerMsg
				if err := json.Unmarshal(payload, &msg); err != nil {
					continue
				}
				switch msg.Type {
				case "state":
					fmt.Printf("[STATE] %s %s\n", msg.State, msg.Text)
					a.mu.Lock()
					leavingGame := a.mode == "game" && msg.State != "game"
					a.mu.Unlock()
					if leavingGame {
						a.clearPlaybackQueue()
						_ = pcmOut.Drop()
						_ = pcmOut.Prepare()
					}
					a.applyState(msg.State, msg.Text)
				case "reminder_clock", "reminder_command":
					var command reminderCommand
					if err := json.Unmarshal(payload, &command); err != nil {
						continue
					}
					if msg.Type == "reminder_command" && command.ID > 0 {
						a.sendJSON(a.reminders.apply(command))
					} else if msg.Type == "reminder_clock" && a.reminders != nil {
						a.reminders.syncClock(command.Now)
					}
				case "wake_detected":
					a.acceptWake()
				case "wake_paused":
					if msg.RetrySeconds > 0 && msg.RetrySeconds <= 86400 {
						a.mu.Lock()
						a.wakePausedUntil = time.Now().Add(time.Duration(msg.RetrySeconds) * time.Second)
						a.mu.Unlock()
					}
				case "dashboard":
					a.mu.Lock()
					a.vocabAvailable = msg.VocabEnabled
					a.wakeAvailable = msg.WakeEnabled
					a.dashboard = DashboardInfo{
						Ready:   true,
						Time:    msg.Time,
						Date:    msg.Date,
						Weekday: msg.Weekday,
						City:    msg.City,
						Temp:    msg.Temp,
						Range:   msg.Range,
						Cond:    msg.Cond,
						Icon:    msg.Icon,
						CPU:     msg.CPU,
						Mem:     msg.Mem,
						Disk:    msg.Disk,
						Usage:   msg.Usage,
					}
					a.mu.Unlock()
				case "audio_end":
					a.mu.Lock()
					gen := a.playCancel
					a.mu.Unlock()
					a.playCh <- playChunk{gen: gen, data: nil}
				}
			}
		}

		a.clearPlaybackQueue()
		_ = pcmOut.Drop()
		_ = pcmOut.Prepare()
		_ = ws.Close()
		a.mu.Lock()
		a.ws = nil
		a.connected = false
		a.mode = "disconnected"
		a.changeExpression(sleeping, time.Now())
		a.mu.Unlock()
		if time.Since(connectedAt) >= 30*time.Second {
			delay = firstDelay
		}
		pauseReconnect()
	}
}

func startWatchdogFeeder() {
	f, err := os.OpenFile("/dev/watchdog", os.O_WRONLY, 0)
	if err != nil {
		fmt.Printf("[WDT] Unable to open /dev/watchdog: %v\n", err)
		return
	}
	fmt.Println("[WDT] Hardware watchdog feeder active (10s interval)")
	go func() {
		defer f.Close()
		ticker := time.NewTicker(10 * time.Second)
		defer ticker.Stop()
		for {
			_, _ = f.Write([]byte("1"))
			<-ticker.C
		}
	}()
}

func initAudioMixer() {
	cmds := [][]string{
		{"tinymix", "28", "i2s"},
		{"tinymix", "35", "1"},
		{"tinymix", "15", strconv.Itoa(bootVolume)},
		{"tinymix", "18", "1"},
		{"tinymix", "19", "1"},
	}
	for _, args := range cmds {
		_ = exec.Command(args[0], args[1:]...).Run()
	}
}

func runBatterySafetyLoop() {
	ticker := time.NewTicker(30 * time.Second)
	defer ticker.Stop()
	lowCount := 0
	for range ticker.C {
		pct, charging := ReadBatteryInfo()
		if !charging && pct > 0 && pct <= 5 {
			lowCount++
			fmt.Printf("[PWR] Low battery warning: %d%% (%d/2)\n", pct, lowCount)
			if lowCount >= 2 {
				fmt.Println("[PWR] Battery critically low -> safe poweroff")
				_ = exec.Command("sync").Run()
				_ = exec.Command("poweroff").Run()
				return
			}
		} else {
			lowCount = 0
		}
	}
}

func main() {
	serverURL := flag.String("server", "", "override the provisioned WebSocket relay URL")
	configPath := flag.String("cloud-config", "/var/upgrade/gs705b-cloud.json", "robot cloud provisioning JSON file")
	version := flag.Bool("version", false, "print the OTA release number")
	otaOnly := flag.Bool("check-update", false, "check and stage an OTA release without opening robot hardware")
	flag.Parse()

	if *version {
		fmt.Println(buildVersion)
		return
	}
	var cloud *CloudConfig
	executable, err := os.Executable()
	if err == nil {
		cloud, err = loadCloudConfig(*configPath, *serverURL)
	}
	if err != nil {
		fmt.Fprintf(os.Stderr, "Cloud provisioning required or invalid: %v\n", err)
		os.Exit(1)
	}
	*serverURL = cloud.ServerURL
	if *otaOnly {
		staged, err := checkUpdate(*serverURL, executable, cloud)
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		fmt.Printf("OTA staged: %t\n", staged)
		return
	}

	signal.Ignore(syscall.SIGHUP)
	fmt.Printf("GS705B AI Client starting (server=%s)\n", *serverURL)
	startWatchdogFeeder()
	wakeBacklight()
	initAudioMixer()
	go runBatterySafetyLoop()

	pcmOut, err := OpenALSAPCM("/dev/snd/pcmC0D0p", false, 48000, 2, 768, 7680)
	if err != nil {
		fmt.Fprintf(os.Stderr, "Failed to open playback ALSA: %v\n", err)
		os.Exit(1)
	}
	defer pcmOut.Close()

	pcmIn, err := OpenALSAPCM("/dev/snd/pcmC0D0c", true, 16000, 2, 256, 2560)
	if err != nil {
		fmt.Fprintf(os.Stderr, "Failed to open capture ALSA: %v\n", err)
		os.Exit(1)
	}
	defer pcmIn.Close()

	app := NewApp(*serverURL)
	app.cloud = cloud
	app.reminders, err = openReminderStore(filepath.Join(filepath.Dir(*configPath), "gs705b-reminders.json"))
	if err != nil {
		fmt.Printf("[REMINDER] Could not load reminder storage: %v\n", err)
	} else {
		go app.runReminders()
	}
	app.wakeMuteFile = filepath.Join(filepath.Dir(*configPath), "gs705b-wake-disabled")
	_, wakeMuteError := os.Stat(app.wakeMuteFile)
	app.wakeMuted = wakeMuteError == nil
	if cloud != nil {
		app.selectedBackend = "deepseek"
		go runOTA(*serverURL, executable, cloud)
	}

	go RunUILoop(app.getUIState, app.frameCh)
	StartInputListeners(app.inputCh)
	go app.runPlaybackLoop(pcmOut)
	go app.runCaptureLoop(pcmIn)
	go app.runUplinkLoop()
	go app.runInputHandler(pcmOut)
	go app.runIdleTimeoutLoop()
	go app.runWSLoop(pcmOut)

	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, syscall.SIGINT, syscall.SIGTERM)
	if trial := os.Getenv("GS705B_OTA_TRIAL"); trial != "" {
		if err := os.Remove(trial); err != nil {
			fmt.Fprintf(os.Stderr, "Cannot confirm OTA boot: %v\n", err)
			os.Exit(1)
		}
	}
	<-sigCh
	fmt.Println("Shutting down...")
}
