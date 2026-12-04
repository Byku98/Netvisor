package signature

import (
	"encoding/base64"
	"encoding/hex"
)

func base64Encode(b []byte) string { return base64.StdEncoding.EncodeToString(b) }
func hexEncode(b []byte) string    { return hex.EncodeToString(b) }
