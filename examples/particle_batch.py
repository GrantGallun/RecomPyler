"""Filter and append particles, advance them repeatedly, then measure their combined energy."""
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


def simulate(n, steps, dt):
    particles = []
    for i in range(n):
        if i % 3:
            particles.append(Particle(i * 0.125, (i % 7) * 0.25))
    for step in range(steps):
        for p in particles:
            p.advance(dt)
    return energy(particles)


if __name__ == "__main__":
    print(simulate(int(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3])))
