"""Vehicle profile: sensor scale factors and the sensor-to-rocket axis mapping.

Rocket axes: +Z along the rocket toward the nose, +Y out of the component side of the board,
+X completes the right-handed set. The mapping belongs to one vehicle and one mounting of the
sensor, so it lives in the profile (web/vehicles/<id>.json), not in code.
"""
import json
import pathlib

VEHICLES = pathlib.Path(__file__).resolve().parent.parent / "web" / "vehicles"
G0 = 9.80665
DET_TOLERANCE = 1e-9     # a rotation's determinant is +1; a matrix of decimals reaches it only this closely
ORTHO_TOLERANCE = 1e-9   # and its rows are unit length and perpendicular, to this closeness


def _det3(m):
    return (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
            - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
            + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))


def is_rotation(m):
    """True for a rotation: rows of unit length, perpendicular to each other (so the transpose is the inverse),
    and determinant +1 (a reflection has -1). Both within the tolerances; NaN is refused."""
    for i in range(3):
        for j in range(3):
            dot = m[i][0] * m[j][0] + m[i][1] * m[j][1] + m[i][2] * m[j][2]
            if not abs(dot - (1 if i == j else 0)) <= ORTHO_TOLERANCE:
                return False
    return abs(_det3(m) - 1) <= DET_TOLERANCE


class Vehicle:
    def __init__(self, profile):
        self.profile = profile
        self.id = profile["id"]
        imu = profile["imu"]
        self.matrix = [list(row) for row in imu["sensor_to_rocket"]]  # M[rocket][sensor]
        if not is_rotation(self.matrix):
            raise ValueError("sensor_to_rocket must be a rotation (orthonormal rows, determinant +1)")
        self.accel_g_per_lsb = imu["accel_g_per_lsb"]
        self.gyro_dps_per_lsb = imu["gyro_dps_per_lsb"]

    def to_rocket(self, s):
        """A sensor-frame vector (any unit, raw counts included) in rocket axes."""
        m = self.matrix
        return tuple(m[k][0] * s[0] + m[k][1] * s[1] + m[k][2] * s[2] for k in range(3))

    def to_sensor(self, r):
        """Inverse of to_rocket (the transpose, because the matrix is a rotation)."""
        m = self.matrix
        return tuple(m[0][k] * r[0] + m[1][k] * r[1] + m[2][k] * r[2] for k in range(3))


def load(vehicle_id="peregrine-1"):
    return Vehicle(json.loads((VEHICLES / (vehicle_id + ".json")).read_text("utf-8")))
