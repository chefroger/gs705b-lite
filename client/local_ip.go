package main

import "net"

// getLocalIPv4 returns the active IPv4 address, preferring the robot’s Wi-Fi interface.
func getLocalIPv4() string {
	ifaces, err := net.Interfaces()
	if err != nil {
		return ""
	}

	pickFrom := func(onlyWlan bool) string {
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
				return ip4.String()
			}
		}
		return ""
	}

	if ip := pickFrom(true); ip != "" {
		return ip
	}
	return pickFrom(false)
}
