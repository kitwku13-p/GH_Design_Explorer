"""Process-wide state that must survive module reloads. Never reload this module."""
server = None
thread = None
bridge = None
ui = None          # settings panel (Eto form)
web_proc = None    # Flask subprocess started from the panel
gen_thread = None
last_project = None  # folder of the last generation started from the panel
web_addr = None
