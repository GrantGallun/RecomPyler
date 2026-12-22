"""Update a collection of particles, then measure their combined energy."""
import sys


class Particle:
    __slots__ = ("x", "velocity")

    def __init__(self, x, velocity):
        self.x = x
        self.velocity = velocity

    def advance(self, dt):
        self.velocity -= self.x * dt
        self.x += self.velocity * dt

    def energy(self):
        return 0.5 * (self.x * self.x + self.velocity * self.velocity)


def energy(particles):
    total = 0.0
    for p in particles:
        total += p.energy()
    return total


def simulate(n, dt):
    particles = [Particle(i * 0.125, (i % 7) * 0.25) for i in range(n)]
    for p in particles:
        p.advance(dt)
    return energy(particles)


if __name__ == "__main__":
    print(simulate(int(sys.argv[1]), float(sys.argv[2])))
