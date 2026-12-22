"""Scale an integer sensor reading using a local package."""
import sys
from rp_signals.transform import calibrate

reading = int(sys.argv[1])
gain = int(sys.argv[2])
print(calibrate(reading, gain=gain))
