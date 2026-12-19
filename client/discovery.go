package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"time"
)

type discoverReply struct {
	Type string `json:"type"`
	Port int    `json:"port"`
}

// GetLocalIPv4AndBroadcast returns the robot's active LAN IPv4 and subnet broadcast address.
func GetLocalIPv4AndBroadcast() (string, string) {
	ifaces, err := net.Interfaces()
	if err != nil {
		return "", "255.255.255.255"
	}

	pickFrom := func(onlyWlan bool) (string, string) {
		for _, iface := range ifaces {
			if iface.Flags&net.FlagUp == 0 || iface.Flags&net.FlagLoopback != 0 {
				continue
			}
			if onlyWlan && iface.Name != "wlan0" {
				continue
			}
			addrs, err := iface.Addrs()
			if err != nil {
				continue
			}
			for _, a := range addrs {
				ipNet, ok := a.(*net.IPNet)
				if !ok {
					continue
				}
				ip4 := ipNet.IP.To4()
				if ip4 == nil || ip4.IsLoopback() {
					continue
				}
				bcast := make(net.IP, 4)
				for i := 0; i < 4; i++ {
					bcast[i] = ip4[i] | ^ipNet.Mask[i]
				}
				return ip4.String(), bcast.String()
			}
		}
		return "", ""
	}

	if ip, bcast := pickFrom(true); ip != "" {
		return ip, bcast
	}
	if ip, bcast := pickFrom(false); ip != "" {
		return ip, bcast
	}
	return "", "255.255.255.255"
}

// DiscoverServer broadcasts a UDP probe on the LAN to automatically locate the GS705B server.
func DiscoverServer(discoveryPort int, timeout time.Duration) (string, string, error) {
	localIP, subnetBcast := GetLocalIPv4AndBroadcast()
	if localIP == "" {
		return "", "", errors.New("no local IPv4 address yet")
	}

	conn, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4zero, Port: 0})
	if err != nil {
		return "", localIP, err
	}
	defer conn.Close()

	payload, _ := json.Marshal(map[string]string{
		"type":   "gs705b_discover",
		"device": "gs705b",
		"ip":     localIP,
	})

	targets := []string{fmt.Sprintf("%s:%d", subnetBcast, discoveryPort)}
	if subnetBcast != "255.255.255.255" {
		targets = append(targets, fmt.Sprintf("255.255.255.255:%d", discoveryPort))
	}

	for _, t := range targets {
		if dst, err := net.ResolveUDPAddr("udp4", t); err == nil {
			_, _ = conn.WriteToUDP(payload, dst)
		}
	}

	_ = conn.SetReadDeadline(time.Now().Add(timeout))
	buf := make([]byte, 512)
	for {
		n, src, err := conn.ReadFromUDP(buf)
		if err != nil {
			return "", localIP, err
		}
		var rep discoverReply
		if err := json.Unmarshal(buf[:n], &rep); err != nil {
			continue
		}
		if rep.Type == "gs705b_server" && rep.Port > 0 {
			wsURL := fmt.Sprintf("ws://%s:%d", src.IP.String(), rep.Port)
			return wsURL, localIP, nil
		}
	}
}
