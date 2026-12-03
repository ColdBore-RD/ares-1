// Small quaternion and vector helpers. A quaternion is [w, x, y, z] and rotates a vector
// from rocket (body) axes to world axes. World: Z up. Rocket: Z toward the nose.

export const qMul = (a, b) => [
  a[0] * b[0] - a[1] * b[1] - a[2] * b[2] - a[3] * b[3],
  a[0] * b[1] + a[1] * b[0] + a[2] * b[3] - a[3] * b[2],
  a[0] * b[2] - a[1] * b[3] + a[2] * b[0] + a[3] * b[1],
  a[0] * b[3] + a[1] * b[2] - a[2] * b[1] + a[3] * b[0],
];

export const qConj = (q) => [q[0], -q[1], -q[2], -q[3]];

export function qUnit(q) {
  const n = Math.hypot(q[0], q[1], q[2], q[3]) || 1;
  return [q[0] / n, q[1] / n, q[2] / n, q[3] / n];
}

/** Rotate vector v by quaternion q. */
export function qRot(q, v) {
  const [w, x, y, z] = q;
  const tx = 2 * (y * v[2] - z * v[1]);
  const ty = 2 * (z * v[0] - x * v[2]);
  const tz = 2 * (x * v[1] - y * v[0]);
  return [v[0] + w * tx + (y * tz - z * ty), v[1] + w * ty + (z * tx - x * tz), v[2] + w * tz + (x * ty - y * tx)];
}

/** Quaternion of a rotation vector (axis times angle, radians). */
export function qFromRotVec(r) {
  const angle = Math.hypot(r[0], r[1], r[2]);
  if (angle < 1e-9) return qUnit([1, r[0] / 2, r[1] / 2, r[2] / 2]);
  const s = Math.sin(angle / 2) / angle;
  return [Math.cos(angle / 2), r[0] * s, r[1] * s, r[2] * s];
}

/** The smallest rotation that takes unit vector a to unit vector b. */
export function qFromTwo(a, b) {
  const d = a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  if (d < -0.999999) {
    const p = Math.abs(a[0]) < 0.9 ? [1, 0, 0] : [0, 1, 0];
    const c = vUnit(vCross(a, p));
    return [0, c[0], c[1], c[2]];
  }
  const c = vCross(a, b);
  return qUnit([1 + d, c[0], c[1], c[2]]);
}

/** Angle in radians between two rotations. */
export function qAngle(a, b) {
  const d = Math.abs(a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3]);
  return 2 * Math.acos(Math.min(1, d));
}

export const vCross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
export const vDot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
export const vLen = (a) => Math.hypot(a[0], a[1], a[2]);
export function vUnit(a) {
  const n = vLen(a) || 1;
  return [a[0] / n, a[1] / n, a[2] / n];
}

/** Tilt of the nose from vertical, in degrees. */
export function tiltDeg(q) {
  return (Math.acos(Math.max(-1, Math.min(1, qRot(q, [0, 0, 1])[2]))) * 180) / Math.PI;
}
