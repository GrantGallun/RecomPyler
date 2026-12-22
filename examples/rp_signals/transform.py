from .baseline import center


def calibrate(reading, gain):
    return center(reading) * gain
