package main

import (
	"encoding/binary"
	"math"
)

const (
	wakeMagic      = "WAK1"
	bytesPerSecond = 32000 // 16 kHz, mono signed 16-bit PCM.
	wakeMaxBytes   = 2 * bytesPerSecond
	wakePreroll    = bytesPerSecond * 160 / 1000
	wakeEndSilence = bytesPerSecond * 280 / 1000
	wakeMinimum    = bytesPerSecond * 160 / 1000
)

type wakeDetector struct {
	preroll []byte
	clip    []byte
	voice   int
	quiet   int
	floor   float64
	discard bool
}

func (d *wakeDetector) reset() {
	d.preroll = d.preroll[:0]
	d.clip = d.clip[:0]
	d.voice, d.quiet = 0, 0
	d.discard = false
}

func (d *wakeDetector) feed(pcm []byte, rms float64) []byte {
	if d.floor == 0 {
		d.floor = 180
	}
	voiced := rms >= math.Max(420, d.floor*2.8)
	if d.discard {
		if voiced {
			d.quiet = 0
		} else {
			d.quiet += len(pcm)
			if d.quiet >= wakeEndSilence {
				d.reset()
			}
		}
		return nil
	}
	if d.voice == 0 && !voiced {
		d.floor = .97*d.floor + .03*rms
		d.preroll = append(d.preroll, pcm...)
		if extra := len(d.preroll) - wakePreroll; extra > 0 {
			copy(d.preroll, d.preroll[extra:])
			d.preroll = d.preroll[:wakePreroll]
		}
		return nil
	}
	if d.voice == 0 {
		d.clip = append(d.clip, d.preroll...)
	}
	if len(d.clip)+len(pcm) > wakeMaxBytes {
		d.reset()
		d.discard = true
		return nil
	}
	d.clip = append(d.clip, pcm...)
	if voiced {
		d.voice += len(pcm)
		d.quiet = 0
	} else {
		d.quiet += len(pcm)
	}
	if d.quiet < wakeEndSilence {
		return nil
	}

	var packet []byte
	if d.voice >= wakeMinimum {
		packet = make([]byte, len(wakeMagic)+len(d.clip))
		copy(packet, wakeMagic)
		copy(packet[len(wakeMagic):], d.clip)
	}
	d.reset()
	return packet
}

func wakeChime() []byte {
	const samples = 2400
	tone := make([]byte, samples*2)
	for i := 0; i < samples; i++ {
		progress := float64(i) / samples
		gain := math.Sin(math.Pi * progress)
		phase := 2 * math.Pi * (650*progress + 135*progress*progress) * samples / 16000
		v := int16(4200 * gain * math.Sin(phase))
		binary.LittleEndian.PutUint16(tone[2*i:], uint16(v))
	}
	return tone
}
