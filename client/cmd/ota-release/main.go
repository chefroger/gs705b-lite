package main

import (
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"os"
	"path/filepath"

	"gs705b-client/internal/release"
)

func signingKey(path string, initialize bool) (ed25519.PrivateKey, error) {
	seed, err := os.ReadFile(path)
	if errors.Is(err, os.ErrNotExist) && initialize {
		_, key, err := ed25519.GenerateKey(rand.Reader)
		if err != nil {
			return nil, err
		}
		file, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
		if err != nil {
			return nil, err
		}
		_, writeErr := file.Write(key.Seed())
		if err := errors.Join(writeErr, file.Close()); err != nil {
			return nil, err
		}
		return key, nil
	}
	if err != nil {
		return nil, err
	}
	if len(seed) != ed25519.SeedSize {
		return nil, fmt.Errorf("invalid OTA signing seed")
	}
	return ed25519.NewKeyFromSeed(seed), nil
}

func run() error {
	keyPath := flag.String("key", "", "local signing key file")
	initialize := flag.Bool("init", false, "create the key if absent and print its public key")
	version := flag.Uint64("version", 0, "positive release number")
	output := flag.String("out", "", "release directory")
	flag.Parse()
	if *keyPath == "" {
		return fmt.Errorf("-key is required")
	}
	key, err := signingKey(*keyPath, *initialize)
	if err != nil {
		return err
	}
	if *initialize {
		fmt.Println(hex.EncodeToString(key.Public().(ed25519.PublicKey)))
		return nil
	}
	if *version == 0 || *output == "" || flag.NArg() != 1 {
		return fmt.Errorf("provide -version, -out and the path to the executable")
	}
	file, err := os.Open(flag.Arg(0))
	if err != nil {
		return err
	}
	defer file.Close()
	stat, err := file.Stat()
	if err != nil {
		return err
	}
	if stat.Size() <= 0 || stat.Size() > release.MaxSize {
		return fmt.Errorf("executable size is out of range")
	}
	if err := release.CheckExecutable(file); err != nil {
		return err
	}
	binary, err := os.ReadFile(flag.Arg(0))
	if err != nil {
		return err
	}
	hash := sha256.Sum256(binary)
	manifest := release.Manifest{
		Version: *version, Platform: release.Platform, Size: int64(len(binary)),
		SHA256: hex.EncodeToString(hash[:]),
	}
	payload, err := json.Marshal(manifest)
	if err != nil {
		return err
	}
	signed, err := json.Marshal(release.Signed{
		Payload: payload, Signature: ed25519.Sign(key, payload),
	})
	if err != nil {
		return err
	}
	if err := os.MkdirAll(*output, 0755); err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(*output, manifest.SHA256+".bin"), binary, 0644); err != nil {
		return err
	}
	return os.WriteFile(filepath.Join(*output, "manifest.json"), signed, 0644)
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
