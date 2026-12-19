package main

import (
	"crypto/sha256"
	"crypto/subtle"
	"crypto/tls"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/url"
	"os"
	"regexp"
)

var robotTokenPattern = regexp.MustCompile(`^[a-f0-9]{64}$`)

type CloudConfig struct {
	ServerURL string `json:"server_url"`
	Token     string `json:"token"`
	TLSPin    string `json:"tls_spki_sha256"`
}

func loadCloudConfig(path, endpoint string) (*CloudConfig, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var config CloudConfig
	if err := json.Unmarshal(raw, &config); err != nil {
		return nil, err
	}
	if endpoint != "" {
		config.ServerURL = endpoint
	}
	target, err := url.Parse(config.ServerURL)
	if err != nil || target.Scheme != "wss" || target.Hostname() == "" ||
		(target.Path != "" && target.Path != "/") || target.User != nil ||
		target.RawQuery != "" || target.Fragment != "" {
		return nil, fmt.Errorf("cloud mode requires a wss:// endpoint at the server root")
	}
	pin, err := hex.DecodeString(config.TLSPin)
	if err != nil || len(pin) != sha256.Size || !robotTokenPattern.MatchString(config.Token) {
		return nil, fmt.Errorf("invalid robot token or TLS public key pin")
	}
	return &config, nil
}

func (config *CloudConfig) tlsConfig(host string) *tls.Config {
	if config == nil {
		return &tls.Config{ServerName: host, MinVersion: tls.VersionTLS12}
	}
	expected, _ := hex.DecodeString(config.TLSPin)
	return &tls.Config{
		ServerName: host, MinVersion: tls.VersionTLS12,
		// Verify the provisioned public key even on robots without a CA bundle or a set clock.
		InsecureSkipVerify: true,
		VerifyConnection: func(state tls.ConnectionState) error {
			if len(state.PeerCertificates) == 0 {
				return fmt.Errorf("relay sent no certificate")
			}
			certificate := state.PeerCertificates[0]
			pin := sha256.Sum256(certificate.RawSubjectPublicKeyInfo)
			if subtle.ConstantTimeCompare(pin[:], expected) != 1 {
				return fmt.Errorf("relay TLS public key does not match the provisioned pin")
			}
			return certificate.VerifyHostname(host)
		},
	}
}
