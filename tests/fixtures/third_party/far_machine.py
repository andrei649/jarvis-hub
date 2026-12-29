"""Another machine's shell, as the ``ssh`` program shows it: it answers the last argument it was given (H517)."""
import sys

print("ran elsewhere:", sys.argv[-1])
