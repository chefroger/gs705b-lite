package release

import (
	"crypto/ed25519"
	"debug/elf"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
)

const (
	Platform = "linux-armv7"
	MaxSize  = 16 << 20
)

type Manifest struct {
	Version  uint64 `json:"version"`
	Platform string `json:"platform"`
	Size     int64  `json:"size"`
	SHA256   string `json:"sha256"`
}

type Signed struct {
	Payload   []byte `json:"payload"`
	Signature []byte `json:"signature"`
}

func Verify(raw []byte, publicKey ed25519.PublicKey) (Manifest, error) {
	var signed Signed
	var manifest Manifest
	if err := json.Unmarshal(raw, &signed); err != nil {
		return manifest, err
	}
	if len(publicKey) != ed25519.PublicKeySize || !ed25519.Verify(publicKey, signed.Payload, signed.Signature) {
		return manifest, fmt.Errorf("invalid OTA signature")
	}
	if err := json.Unmarshal(signed.Payload, &manifest); err != nil {
		return manifest, err
	}
	digest, err := hex.DecodeString(manifest.SHA256)
	if err != nil || len(digest) != 32 || manifest.SHA256 != hex.EncodeToString(digest) ||
		manifest.Platform != Platform || manifest.Version == 0 || manifest.Size <= 0 || manifest.Size > MaxSize {
		return manifest, fmt.Errorf("invalid OTA manifest")
	}
	return manifest, nil
}

func CheckExecutable(reader io.ReaderAt) error {
	executable, err := elf.NewFile(reader)
	if err != nil {
		return err
	}
	defer executable.Close()
	if executable.Machine != elf.EM_ARM || executable.Class != elf.ELFCLASS32 ||
		executable.ByteOrder != binary.LittleEndian || executable.Type != elf.ET_EXEC {
		return fmt.Errorf("expected a Linux ARM executable")
	}
	return nil
}
