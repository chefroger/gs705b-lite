package main

import (
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"gs705b-client/internal/release"
)

var buildVersion = "0"
var otaPublicKey string

func otaGet(client *http.Client, endpoint, token string) (*http.Response, error) {
	req, err := http.NewRequest(http.MethodGet, endpoint, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", "Bearer "+token)
	response, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	if response.StatusCode != http.StatusOK {
		response.Body.Close()
		return nil, fmt.Errorf("OTA server returned %s", response.Status)
	}
	return response, nil
}

func checkUpdate(endpoint, executable string, config *CloudConfig) (bool, error) {
	key, err := hex.DecodeString(otaPublicKey)
	if err != nil || len(key) != ed25519.PublicKeySize {
		return false, fmt.Errorf("OTA signing public key is missing or invalid")
	}
	running, err := strconv.ParseUint(buildVersion, 10, 64)
	if err != nil {
		return false, err
	}
	if _, err := os.Stat(executable + ".next"); err == nil {
		return false, nil
	} else if !errors.Is(err, os.ErrNotExist) {
		return false, err
	}
	target, err := url.Parse(endpoint)
	if err != nil {
		return false, err
	}
	transport := &http.Transport{TLSClientConfig: config.tlsConfig(target.Hostname())}
	defer transport.CloseIdleConnections()
	client := &http.Client{
		Transport: transport, Timeout: 2 * time.Minute,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
	target.Scheme = "https"
	target.Path = "/ota/manifest.json"
	response, err := otaGet(client, target.String(), config.Token)
	if err != nil {
		return false, err
	}
	raw, err := io.ReadAll(io.LimitReader(response.Body, 4097))
	response.Body.Close()
	if err != nil || len(raw) > 4096 {
		return false, fmt.Errorf("cannot read OTA manifest")
	}
	manifest, err := release.Verify(raw, ed25519.PublicKey(key))
	if err != nil {
		return false, err
	}
	failed, err := os.ReadFile(executable + ".failed")
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return false, err
	}
	failedVersion, _ := strconv.ParseUint(strings.TrimSpace(string(failed)), 10, 64)
	if manifest.Version <= running || manifest.Version <= failedVersion {
		return false, nil
	}

	target.Path = "/ota/" + manifest.SHA256 + ".bin"
	response, err = otaGet(client, target.String(), config.Token)
	if err != nil {
		return false, err
	}
	defer response.Body.Close()
	return stageUpdate(response.Body, executable, manifest)
}

func stageUpdate(source io.Reader, executable string, manifest release.Manifest) (bool, error) {
	file, err := os.CreateTemp(filepath.Dir(executable), ".gs705b-ota-*")
	if err != nil {
		return false, err
	}
	defer os.Remove(file.Name())
	defer file.Close()

	digest := sha256.New()
	count, err := io.Copy(io.MultiWriter(file, digest), io.LimitReader(source, manifest.Size+1))
	if err != nil || count != manifest.Size || hex.EncodeToString(digest.Sum(nil)) != manifest.SHA256 {
		return false, fmt.Errorf("OTA executable size or SHA-256 mismatch")
	}
	if err := release.CheckExecutable(file); err != nil {
		return false, err
	}
	if err := file.Chmod(0755); err != nil {
		return false, err
	}
	if err := file.Sync(); err != nil {
		return false, err
	}
	if err := file.Close(); err != nil {
		return false, err
	}
	if err := os.Rename(file.Name(), executable+".next"); err != nil {
		return false, err
	}
	dir, err := os.Open(filepath.Dir(executable))
	if err != nil {
		return false, err
	}
	defer dir.Close()
	return true, dir.Sync()
}

func runOTA(endpoint, executable string, config *CloudConfig) {
	for {
		staged, err := checkUpdate(endpoint, executable, config)
		if err != nil {
			fmt.Printf("[OTA] Update check failed: %v\n", err)
		} else if staged {
			fmt.Println("[OTA] Verified update will install at the next boot")
		}
		time.Sleep(time.Hour)
	}
}
