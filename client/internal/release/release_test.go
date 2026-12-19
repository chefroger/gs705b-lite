package release

import (
	"crypto/ed25519"
	"crypto/rand"
	"encoding/json"
	"strings"
	"testing"
)

func TestVerifySignedManifest(t *testing.T) {
	public, private, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	manifest := Manifest{Version: 2, Platform: Platform, Size: 512, SHA256: strings.Repeat("a", 64)}
	payload, err := json.Marshal(manifest)
	if err != nil {
		t.Fatal(err)
	}
	signed := Signed{Payload: payload, Signature: ed25519.Sign(private, payload)}
	verify := func(signed Signed) (Manifest, error) {
		t.Helper()
		encoded, err := json.Marshal(signed)
		if err != nil {
			t.Fatal(err)
		}
		return Verify(encoded, public)
	}

	if result, err := verify(signed); err != nil || result != manifest {
		t.Fatalf("valid release: %+v, %v", result, err)
	}
	signed.Payload = []byte(strings.Replace(string(payload), `"version":2`, `"version":3`, 1))
	if _, err := verify(signed); err == nil {
		t.Fatal("accepted changed manifest with original signature")
	}
	invalid := []byte(strings.Replace(string(payload), Platform, "linux-amd64", 1))
	if _, err := verify(Signed{Payload: invalid, Signature: ed25519.Sign(private, invalid)}); err == nil {
		t.Fatal("accepted signed manifest for the wrong platform")
	}
}
