package main

import (
	"encoding/binary"
	"fmt"
	"os"
	"syscall"
	"unsafe"
)

// Linux ALSA PCM ioctl constants for 32-bit ARM (Linux 3.10)
// sizeof(snd_pcm_hw_params) = 604 (0x25c), sizeof(snd_pcm_sw_params) = 104 (0x68), sizeof(snd_xferi) = 12 (0x0c)
const (
	sndrvPcmIoctlHwRefine    = 0xc25c4110
	sndrvPcmIoctlHwParams    = 0xc25c4111
	sndrvPcmIoctlSwParams    = 0xc0684113
	sndrvPcmIoctlPrepare     = 0x00004140
	sndrvPcmIoctlDrop        = 0x00004143
	sndrvPcmIoctlDrain       = 0x00004144
	sndrvPcmIoctlWriteiFrame = 0x400c4150
	sndrvPcmIoctlReadiFrame  = 0x800c4151

	sndrvPcmAccessRWInterleaved = 3
	sndrvPcmFormatS32LE         = 10

	// Masks indices
	sndrvPcmHwParamAccess    = 0
	sndrvPcmHwParamFormat    = 1
	sndrvPcmHwParamSubformat = 2

	// Interval indices (offset by 8 in kernel, 0-based in intervals[])
	sndrvPcmHwParamChannels   = 2 // 10 - 8
	sndrvPcmHwParamRate       = 3 // 11 - 8
	sndrvPcmHwParamPeriodSize = 5 // 13 - 8
	sndrvPcmHwParamBufferSize = 9 // 17 - 8
)

type sndMask struct {
	bits [8]uint32 // 32 bytes
}

type sndInterval struct {
	min   uint32
	max   uint32
	flags uint32 // bit0:openmin, bit1:openmax, bit2:integer, bit3:empty
}

// sizeof(snd_pcm_hw_params) == 608 bytes (0x260) on 32-bit ARM
type sndPcmHwParams struct {
	flags     uint32
	masks     [3]sndMask
	mres      [5]sndMask
	intervals [12]sndInterval
	ires      [9]sndInterval
	rmask     uint32
	cmask     uint32
	info      uint32
	msbits    uint32
	rateNum   uint32
	rateDen   uint32
	fifoSize  uint32 // snd_pcm_uframes_t is 32-bit on ARM
	reserved  [64]byte
}

// sizeof(snd_pcm_sw_params) == 104 bytes (0x68) on 32-bit ARM
type sndPcmSwParams struct {
	tstampMode       int32
	periodStep       uint32
	sleepMin         uint32
	availMin         uint32
	xferAlign        uint32
	startThreshold   uint32
	stopThreshold    uint32
	silenceThreshold uint32
	silenceSize      uint32
	boundary         uint32
	reserved         [64]byte
}

// sizeof(snd_xferi) == 12 bytes (0x0c) on 32-bit ARM
type sndXferi struct {
	result int32
	buf    uintptr
	frames uint32
}

type ALSAPCM struct {
	file       *os.File
	fd         uintptr
	channels   uint32
	rate       uint32
	periodSize uint32
	isCapture  bool
}

func initHwParams(p *sndPcmHwParams) {
	*p = sndPcmHwParams{}
	for i := range p.masks {
		for j := range p.masks[i].bits {
			p.masks[i].bits[j] = 0xffffffff
		}
	}
	for i := range p.intervals {
		p.intervals[i].min = 0
		p.intervals[i].max = 0xffffffff
	}
	p.rmask = 0xffffffff
	p.cmask = 0
}

func setMask(p *sndPcmHwParams, idx int, val uint32) {
	for j := range p.masks[idx].bits {
		p.masks[idx].bits[j] = 0
	}
	p.masks[idx].bits[val/32] = 1 << (val % 32)
}

func setIntervalVal(p *sndPcmHwParams, idx int, val uint32) {
	p.intervals[idx].min = val
	p.intervals[idx].max = val
	p.intervals[idx].flags = 0x04 // integer
}

func ioctl(fd, req, arg uintptr) error {
	_, _, errno := syscall.Syscall(syscall.SYS_IOCTL, fd, req, arg)
	if errno != 0 {
		return errno
	}
	return nil
}

func OpenALSAPCM(devPath string, isCapture bool, rate, channels, periodSize, bufferSize uint32) (*ALSAPCM, error) {
	flag := os.O_RDWR
	f, err := os.OpenFile(devPath, flag, 0)
	if err != nil {
		return nil, fmt.Errorf("open %s: %w", devPath, err)
	}
	fd := f.Fd()

	var hw sndPcmHwParams
	initHwParams(&hw)
	setMask(&hw, sndrvPcmHwParamAccess, sndrvPcmAccessRWInterleaved)
	setMask(&hw, sndrvPcmHwParamFormat, sndrvPcmFormatS32LE)
	setMask(&hw, sndrvPcmHwParamSubformat, 0)
	setIntervalVal(&hw, sndrvPcmHwParamChannels, channels)
	setIntervalVal(&hw, sndrvPcmHwParamRate, rate)
	setIntervalVal(&hw, sndrvPcmHwParamPeriodSize, periodSize)
	setIntervalVal(&hw, sndrvPcmHwParamBufferSize, bufferSize)

	if err := ioctl(fd, sndrvPcmIoctlHwParams, uintptr(unsafe.Pointer(&hw))); err != nil {
		f.Close()
		return nil, fmt.Errorf("HW_PARAMS %s: %w", devPath, err)
	}

	var sw sndPcmSwParams
	sw.tstampMode = 0
	sw.periodStep = 1
	sw.availMin = periodSize
	if isCapture {
		sw.startThreshold = 1
	} else {
		sw.startThreshold = periodSize * 2
	}
	sw.stopThreshold = bufferSize
	sw.xferAlign = 1
	if err := ioctl(fd, sndrvPcmIoctlSwParams, uintptr(unsafe.Pointer(&sw))); err != nil {
		f.Close()
		return nil, fmt.Errorf("SW_PARAMS %s: %w", devPath, err)
	}

	if err := ioctl(fd, sndrvPcmIoctlPrepare, 0); err != nil {
		f.Close()
		return nil, fmt.Errorf("PREPARE %s: %w", devPath, err)
	}

	return &ALSAPCM{
		file:       f,
		fd:         fd,
		channels:   channels,
		rate:       rate,
		periodSize: periodSize,
		isCapture:  isCapture,
	}, nil
}

func (a *ALSAPCM) Prepare() error {
	return ioctl(a.fd, sndrvPcmIoctlPrepare, 0)
}

func (a *ALSAPCM) Drop() error {
	return ioctl(a.fd, sndrvPcmIoctlDrop, 0)
}

func (a *ALSAPCM) Drain() error {
	return ioctl(a.fd, sndrvPcmIoctlDrain, 0)
}

func (a *ALSAPCM) Close() error {
	_ = a.Drop()
	return a.file.Close()
}

// ReadFrames reads S32_LE stereo frames into rawBuf (length >= frames * channels * 4)
func (a *ALSAPCM) ReadFrames(rawBuf []byte, frames uint32) (int, error) {
	xfer := sndXferi{
		buf:    uintptr(unsafe.Pointer(&rawBuf[0])),
		frames: frames,
	}
	err := ioctl(a.fd, sndrvPcmIoctlReadiFrame, uintptr(unsafe.Pointer(&xfer)))
	if err == syscall.EPIPE {
		_ = a.Prepare()
		err = ioctl(a.fd, sndrvPcmIoctlReadiFrame, uintptr(unsafe.Pointer(&xfer)))
	}
	if err != nil {
		return 0, err
	}
	return int(xfer.result), nil
}

// WriteFrames writes S32_LE stereo frames from rawBuf
func (a *ALSAPCM) WriteFrames(rawBuf []byte, frames uint32) (int, error) {
	xfer := sndXferi{
		buf:    uintptr(unsafe.Pointer(&rawBuf[0])),
		frames: frames,
	}
	err := ioctl(a.fd, sndrvPcmIoctlWriteiFrame, uintptr(unsafe.Pointer(&xfer)))
	if err == syscall.EPIPE {
		_ = a.Prepare()
		err = ioctl(a.fd, sndrvPcmIoctlWriteiFrame, uintptr(unsafe.Pointer(&xfer)))
	}
	if err != nil {
		return 0, err
	}
	return int(xfer.result), nil
}

// ConvertS32StereoToS16Mono converts 16kHz S32_LE stereo (8 bytes/frame) to 16kHz S16_LE mono (2 bytes/frame)
// Returns mono PCM bytes and normalized RMS [0..1].
func ConvertS32StereoToS16Mono(in []byte, frames int, out []byte) float64 {
	var sumSq float64
	for i := 0; i < frames; i++ {
		off := i * 8
		l := int32(binary.LittleEndian.Uint32(in[off : off+4]))
		s16 := int16(l >> 16)
		binary.LittleEndian.PutUint16(out[i*2:i*2+2], uint16(s16))
		v := float64(s16) / 32768.0
		sumSq += v * v
	}
	if frames == 0 {
		return 0
	}
	rms := sumSq / float64(frames)
	// fast sqrt approximation via Newton or math.Sqrt in caller
	return rms
}

// ConvertS16Mono16kToS32Stereo48k upsamples 16kHz S16_LE mono by 3x to 48kHz S32_LE stereo
// Returns output bytes (len = frames * 3 * 8) and mean-square energy [0..1].
func ConvertS16Mono16kToS32Stereo48k(in []byte) ([]byte, float64) {
	n := len(in) / 2
	if n == 0 {
		return nil, 0
	}
	out := make([]byte, n*3*8)
	var sumSq float64
	for i := 0; i < n; i++ {
		s0 := int32(int16(binary.LittleEndian.Uint16(in[i*2 : i*2+2])))
		s1 := s0
		if i+1 < n {
			s1 = int32(int16(binary.LittleEndian.Uint16(in[(i+1)*2 : (i+1)*2+2])))
		}
		v := float64(s0) / 32768.0
		sumSq += v * v

		p0 := uint32(s0 << 16)
		p1 := uint32(((s0*2 + s1) / 3) << 16)
		p2 := uint32(((s0 + s1*2) / 3) << 16)

		base := i * 24
		binary.LittleEndian.PutUint32(out[base+0:base+4], p0)
		binary.LittleEndian.PutUint32(out[base+4:base+8], p0)
		binary.LittleEndian.PutUint32(out[base+8:base+12], p1)
		binary.LittleEndian.PutUint32(out[base+12:base+16], p1)
		binary.LittleEndian.PutUint32(out[base+16:base+20], p2)
		binary.LittleEndian.PutUint32(out[base+20:base+24], p2)
	}
	return out, sumSq / float64(n)
}
