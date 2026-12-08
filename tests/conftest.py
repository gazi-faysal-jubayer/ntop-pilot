import os
import tempfile

# jobs, cache and catalog go to a throwaway folder; must be set before ntop_pilot is imported
os.environ["NTOP_PILOT_HOME"] = tempfile.mkdtemp(prefix="ntop-pilot-test-")
