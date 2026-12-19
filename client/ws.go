package main

import (
	"bufio"
	"crypto/rand"
	"crypto/sha1"
	"crypto/tls"
	"encoding/base64"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"net/url"
	"strings"
	"sync"
	"time"
)

const (
	wsOpText   = 1
	wsOpBinary = 2
	wsOpClose  = 8
	wsOpPing   = 9
	wsOpPong   = 10

	maxWSMessageBytes = 512 * 1024
)

type WSConn struct {
	conn net.Conn
	br   *bufio.Reader
	wmu  sync.Mutex
}

func DialWS(rawURL string, timeout time.Duration, cloud *CloudConfig) (*WSConn, error) {
	u, err := url.Parse(rawURL)
	if err != nil {
		return nil, err
	}
	isTLS := strings.EqualFold(u.Scheme, "wss") || strings.EqualFold(u.Scheme, "https")
	host := u.Host
	if !strings.Contains(host, ":") {
		if isTLS {
			host += ":443"
		} else {
			host += ":80"
		}
	}
	path := u.RequestURI()
	if path == "" {
		path = "/"
	}

	if cloud != nil && !isTLS {
		return nil, fmt.Errorf("robot authentication requires TLS")
	}

	var conn net.Conn
	if isTLS {
		dialer := &net.Dialer{Timeout: timeout}
		conn, err = tls.DialWithDialer(dialer, "tcp", host, cloud.tlsConfig(u.Hostname()))
	} else {
		conn, err = net.DialTimeout("tcp", host, timeout)
	}
	if err != nil {
		return nil, err
	}

	var keyBytes [16]byte
	_, _ = rand.Read(keyBytes[:])
	wsKey := base64.StdEncoding.EncodeToString(keyBytes[:])

	req := fmt.Sprintf(
		"GET %s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n",
		path, u.Host, wsKey,
	)
	if cloud != nil {
		req += "Authorization: Bearer " + cloud.Token + "\r\n"
	}
	req += "\r\n"
	_ = conn.SetWriteDeadline(time.Now().Add(timeout))
	if _, err := conn.Write([]byte(req)); err != nil {
		conn.Close()
		return nil, err
	}

	br := bufio.NewReaderSize(conn, 128*1024)
	_ = conn.SetReadDeadline(time.Now().Add(timeout))
	statusLine, err := br.ReadString('\n')
	if err != nil {
		conn.Close()
		return nil, err
	}
	parts := strings.Fields(statusLine)
	if len(parts) < 2 || parts[1] != "101" {
		conn.Close()
		return nil, fmt.Errorf("websocket handshake failed: %s", strings.TrimSpace(statusLine))
	}

	expectedAccept := computeAccept(wsKey)
	gotAccept := ""
	for {
		line, err := br.ReadString('\n')
		if err != nil {
			conn.Close()
			return nil, err
		}
		line = strings.TrimSpace(line)
		if line == "" {
			break
		}
		if idx := strings.IndexByte(line, ':'); idx > 0 {
			k := strings.ToLower(strings.TrimSpace(line[:idx]))
			v := strings.TrimSpace(line[idx+1:])
			if k == "sec-websocket-accept" {
				gotAccept = v
			}
		}
	}
	if gotAccept != expectedAccept {
		conn.Close()
		return nil, errors.New("invalid Sec-WebSocket-Accept")
	}

	_ = conn.SetDeadline(time.Time{})
	return &WSConn{conn: conn, br: br}, nil
}

func computeAccept(key string) string {
	h := sha1.New()
	h.Write([]byte(key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"))
	return base64.StdEncoding.EncodeToString(h.Sum(nil))
}

func (c *WSConn) Close() error {
	return c.conn.Close()
}

func (c *WSConn) WriteMessage(opcode byte, payload []byte) error {
	c.wmu.Lock()
	defer c.wmu.Unlock()

	var header [14]byte
	header[0] = 0x80 | (opcode & 0x0f)
	n := len(payload)
	pos := 2
	if n < 126 {
		header[1] = 0x80 | byte(n)
	} else if n <= 65535 {
		header[1] = 0x80 | 126
		binary.BigEndian.PutUint16(header[2:4], uint16(n))
		pos = 4
	} else {
		header[1] = 0x80 | 127
		binary.BigEndian.PutUint64(header[2:10], uint64(n))
		pos = 10
	}

	var mask [4]byte
	_, _ = rand.Read(mask[:])
	copy(header[pos:pos+4], mask[:])
	pos += 4

	frame := make([]byte, pos+n)
	copy(frame[:pos], header[:pos])
	for i := 0; i < n; i++ {
		frame[pos+i] = payload[i] ^ mask[i&3]
	}

	_ = c.conn.SetWriteDeadline(time.Now().Add(5 * time.Second))
	if _, err := c.conn.Write(frame); err != nil {
		return err
	}
	return nil
}

func (c *WSConn) WriteText(s string) error {
	return c.WriteMessage(wsOpText, []byte(s))
}

func (c *WSConn) WriteBinary(b []byte) error {
	return c.WriteMessage(wsOpBinary, b)
}

func (c *WSConn) ReadMessage() (byte, []byte, error) {
	var msgBuf []byte
	var msgOp byte

	for {
		var hdr [2]byte
		if _, err := io.ReadFull(c.br, hdr[:]); err != nil {
			return 0, nil, err
		}
		fin := (hdr[0] & 0x80) != 0
		op := hdr[0] & 0x0f
		masked := (hdr[1] & 0x80) != 0
		length := uint64(hdr[1] & 0x7f)

		if length == 126 {
			var ext [2]byte
			if _, err := io.ReadFull(c.br, ext[:]); err != nil {
				return 0, nil, err
			}
			length = uint64(binary.BigEndian.Uint16(ext[:]))
		} else if length == 127 {
			var ext [8]byte
			if _, err := io.ReadFull(c.br, ext[:]); err != nil {
				return 0, nil, err
			}
			length = binary.BigEndian.Uint64(ext[:])
		}

		var mask [4]byte
		if masked {
			if _, err := io.ReadFull(c.br, mask[:]); err != nil {
				return 0, nil, err
			}
		}

		if err := validateIncomingFrameSize(op, fin, len(msgBuf), length); err != nil {
			return 0, nil, err
		}
		payload := make([]byte, length)
		if length > 0 {
			if _, err := io.ReadFull(c.br, payload); err != nil {
				return 0, nil, err
			}
			if masked {
				for i := range payload {
					payload[i] ^= mask[i&3]
				}
			}
		}

		switch op {
		case wsOpPing:
			_ = c.WriteMessage(wsOpPong, payload)
			continue
		case wsOpPong:
			continue
		case wsOpClose:
			return wsOpClose, payload, io.EOF
		}

		if op != 0 {
			msgOp = op
		}
		msgBuf = append(msgBuf, payload...)
		if fin {
			return msgOp, msgBuf, nil
		}
	}
}

// Check declared lengths before allocating memory for a frame.
func validateIncomingFrameSize(op byte, fin bool, buffered int, length uint64) error {
	switch op {
	case wsOpClose, wsOpPing, wsOpPong:
		if !fin || length > 125 {
			return errors.New("invalid ws control frame size")
		}
	case 0, wsOpText, wsOpBinary:
		if buffered > maxWSMessageBytes || length > uint64(maxWSMessageBytes-buffered) {
			return errors.New("ws message too large")
		}
	default:
		return errors.New("unsupported ws frame opcode")
	}
	return nil
}
