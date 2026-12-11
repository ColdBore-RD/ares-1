// Vehicle profile: sensor scale factors and the sensor-to-rocket axis mapping.
// Rocket axes: +Z along the rocket toward the nose, +Y out of the component side of the
// board, +X completes the right-handed set. The mapping belongs to one vehicle and one
// mounting of the sensor, so it comes from the profile (web/vehicles/<id>.json).

export const G0 = 9.80665;
export const DEG = Math.PI / 180;
export const DET_TOLERANCE = 1e-9; // a rotation's determinant is +1; a matrix of decimals reaches it only this closely
export const ORTHO_TOLERANCE = 1e-9; // and its rows are unit length and perpendicular, to this closeness

function det3(m) {
  return (
    m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1]) -
    m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0]) +
    m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0])
  );
}

/** True for a rotation: rows of unit length, perpendicular to each other (so the transpose is the inverse),
 * and determinant +1 (a reflection has -1). Both within the tolerances; NaN is refused. Same as ares/vehicle.py. */
export function isRotation(m) {
  for (let i = 0; i < 3; i++) {
    for (let j = 0; j < 3; j++) {
      const dot = m[i][0] * m[j][0] + m[i][1] * m[j][1] + m[i][2] * m[j][2];
      if (!(Math.abs(dot - (i === j ? 1 : 0)) <= ORTHO_TOLERANCE)) return false;
    }
  }
  return Math.abs(det3(m) - 1) <= DET_TOLERANCE;
}

export class Vehicle {
  constructor(profile) {
    this.profile = profile;
    this.id = profile.id;
    this.name = profile.name;
    this.matrix = profile.imu.sensor_to_rocket.map((row) => row.slice()); // M[rocket][sensor]
    if (!isRotation(this.matrix)) throw new Error('sensor_to_rocket must be a rotation (orthonormal rows, determinant +1)');
    this.accelGPerLsb = profile.imu.accel_g_per_lsb;
    this.gyroDpsPerLsb = profile.imu.gyro_dps_per_lsb;
  }

  /** A sensor-frame vector (any unit, raw counts included) in rocket axes. */
  toRocket(s) {
    const m = this.matrix;
    return [0, 1, 2].map((k) => m[k][0] * s[0] + m[k][1] * s[1] + m[k][2] * s[2]);
  }

  /** Inverse of toRocket (the transpose, because the matrix is a rotation). */
  toSensor(r) {
    const m = this.matrix;
    return [0, 1, 2].map((k) => m[0][k] * r[0] + m[1][k] * r[1] + m[2][k] * r[2]);
  }
}

export async function loadVehicle(id = 'peregrine-1') {
  const res = await fetch(`vehicles/${id}.json`);
  if (!res.ok) throw new Error(`vehicle profile ${id} not found`);
  return new Vehicle(await res.json());
}
