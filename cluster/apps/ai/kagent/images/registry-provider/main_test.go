package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"strings"
	"testing"
)

func TestRegistryBoundary(t *testing.T) {
	for _, image := range []string{"harbor.rcrumana.xyz.evil.test/x", "docker.io/x", "alpine", "https://harbor.rcrumana.xyz/x"} {
		var out bytes.Buffer
		req := `{"apiVersion":"` + apiVersion + `","kind":"CredentialProviderRequest","image":"` + image + `"}`
		err := serve(strings.NewReader(req), &out, func() ([]byte, error) {
			t.Fatal("read secret for an unrelated registry")
			return nil, nil
		})
		var got response
		if err != nil || json.Unmarshal(out.Bytes(), &got) != nil || len(got.Auth) != 0 {
			t.Fatal("registry boundary failed")
		}
	}
}

func TestCredentialFormats(t *testing.T) {
	for _, config := range []string{
		`{"auths":{"harbor.rcrumana.xyz":{"username":"robot$test","password":"fixture:password"}}}`,
		`{"auths":{"harbor.rcrumana.xyz":{"auth":"cm9ib3QkdGVzdDpmaXh0dXJlOnBhc3N3b3Jk"}}}`,
	} {
		var out bytes.Buffer
		err := serve(strings.NewReader(`{"apiVersion":"`+apiVersion+`","kind":"CredentialProviderRequest","image":"harbor.rcrumana.xyz/mirror/test@sha256:abc"}`), &out, func() ([]byte, error) { return []byte(config), nil })
		var got response
		if err != nil || json.Unmarshal(out.Bytes(), &got) != nil {
			t.Fatal("valid credential rejected")
		}
		if got.Auth[registry] != (credential{"robot$test", "fixture:password"}) || got.CacheKeyType != "Registry" {
			t.Fatal("credential mismatch")
		}
	}
}

func TestFailureDoesNotEmitCredential(t *testing.T) {
	var out bytes.Buffer
	err := serve(strings.NewReader(`{"apiVersion":"`+apiVersion+`","kind":"CredentialProviderRequest","image":"harbor.rcrumana.xyz/test"}`), &out, func() ([]byte, error) { return nil, errors.New("private fixture") })
	if err == nil || out.Len() != 0 || strings.Contains(err.Error(), "private fixture") {
		t.Fatal("credential file error escaped its boundary")
	}
}
