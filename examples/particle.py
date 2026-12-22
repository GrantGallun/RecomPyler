"""Integrate a damped oscillator with a mutable particle."""
import sys


class Particle:
    def __init__(self, position, velocity):
        self.position = position
        self.velocity = velocity

    def advance(self, dt):
        force = -self.position - 0.005 * self.velocity
        self.velocity += force * dt
        self.position += self.velocity * dt

    def energy(self):
        return 0.5 * (self.position * self.position + self.velocity * self.velocity)


def simulate(steps, dt):
    p = Particle(1.0, 0.0)
    for i in range(steps):
        p.advance(dt)
    return p.energy()


if __name__ == "__main__":
    print(simulate(int(sys.argv[1]), float(sys.argv[2])))
