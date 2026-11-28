#!/usr/bin/env python3
"""窓内で実行され、自プロセスの監査セッションID(asid)を引数のファイルへ書く。
`screen -X screen` の引数に長い python -c を渡すと screen のコマンド解析で壊れるため、別ファイルにしてある。"""
import ctypes
import ctypes.util
import struct
import sys

lib = ctypes.CDLL(ctypes.util.find_library("System"))
buf = ctypes.create_string_buffer(64)
if lib.getaudit_addr(buf, 64) != 0:
    sys.exit(1)
with open(sys.argv[1], "w") as f:
    f.write(str(struct.unpack_from("i", buf.raw, 36)[0]) + "\n")
