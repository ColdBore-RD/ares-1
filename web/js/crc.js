// The two checksums of the log format and the USB protocol (docs/log-format.md).

const T16 = new Uint16Array(256);
for (let i = 0; i < 256; i++) {
  let c = i << 8;
  for (let k = 0; k < 8; k++) c = c & 0x8000 ? (c << 1) ^ 0x1021 : c << 1;
  T16[i] = c & 0xffff;
}

/** CRC-16/CCITT-FALSE: polynomial 0x1021, start 0xFFFF. crc16("123456789") is 0x29B1. */
export function crc16(bytes, start = 0, end = bytes.length) {
  let crc = 0xffff;
  for (let i = start; i < end; i++) crc = ((crc << 8) & 0xffff) ^ T16[(crc >> 8) ^ bytes[i]];
  return crc;
}

const T32 = new Uint32Array(256);
for (let i = 0; i < 256; i++) {
  let c = i;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  T32[i] = c >>> 0;
}

/** CRC-32 as in zip and PNG. crc32("123456789") is 0xCBF43926. */
export function crc32(bytes) {
  let c = 0xffffffff;
  for (let i = 0; i < bytes.length; i++) c = T32[(c ^ bytes[i]) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}
