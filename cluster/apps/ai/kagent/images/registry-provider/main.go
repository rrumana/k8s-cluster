// A local, network-free kubelet CredentialProvider for Substrate's image cache.
// The read-only Harbor robot Secret is mounted only into atelet, never actors.
package main

import (
	"encoding/base64"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"os"
	"strings"
)

const registry = "harbor.rcrumana.xyz"
const apiVersion = "credentialprovider.kubelet.k8s.io/v1"

type request struct {
	APIVersion string `json:"apiVersion"`
	Kind       string `json:"kind"`
	Image      string `json:"image"`
}
type credential struct {
	Username string `json:"username"`
	Password string `json:"password"`
}
type response struct {
	APIVersion    string                `json:"apiVersion"`
	Kind          string                `json:"kind"`
	CacheKeyType  string                `json:"cacheKeyType"`
	CacheDuration string                `json:"cacheDuration"`
	Auth          map[string]credential `json:"auth"`
}

func serve(input io.Reader, output io.Writer, load func() ([]byte, error)) error {
	var req request
	if err := json.NewDecoder(io.LimitReader(input, 1<<20)).Decode(&req); err != nil {
		return fmt.Errorf("invalid credential request")
	}
	if req.APIVersion != apiVersion || req.Kind != "CredentialProviderRequest" {
		return fmt.Errorf("unsupported credential request")
	}
	res := response{apiVersion, "CredentialProviderResponse", "Registry", "1m", map[string]credential{}}
	// Exact registry match: never disclose Harbor credentials for another host,
	// a lookalike hostname, or an unqualified image name.
	if strings.SplitN(req.Image, "/", 2)[0] != registry {
		return json.NewEncoder(output).Encode(res)
	}
	data, err := load()
	if err != nil {
		return fmt.Errorf("registry credential file unavailable")
	}
	var config struct {
		Auths map[string]struct {
			Username string `json:"username"`
			Password string `json:"password"`
			Auth     string `json:"auth"`
		} `json:"auths"`
	}
	if json.Unmarshal(data, &config) != nil {
		return fmt.Errorf("invalid registry credential file")
	}
	auth, ok := config.Auths[registry]
	if !ok {
		auth, ok = config.Auths["https://"+registry]
	}
	if !ok {
		return fmt.Errorf("registry credential is missing")
	}
	if auth.Username == "" || auth.Password == "" {
		raw, err := base64.StdEncoding.DecodeString(auth.Auth)
		if err != nil {
			return fmt.Errorf("invalid registry credential encoding")
		}
		auth.Username, auth.Password, ok = strings.Cut(string(raw), ":")
		if !ok {
			return fmt.Errorf("invalid registry credential format")
		}
	}
	if auth.Username == "" || auth.Password == "" {
		return fmt.Errorf("registry credential is empty")
	}
	res.Auth[registry] = credential{auth.Username, auth.Password}
	return json.NewEncoder(output).Encode(res)
}

func main() {
	path := flag.String("docker-config", "", "Projected read-only Docker config")
	flag.Parse()
	if *path == "" || serve(os.Stdin, os.Stdout, func() ([]byte, error) { return os.ReadFile(*path) }) != nil {
		// Never print request data, credentials, or underlying decoder errors.
		fmt.Fprintln(os.Stderr, "registry credential provider failed")
		os.Exit(1)
	}
}
