"""Version shared by the application and its Windows package."""

# Increase the minor number for each small release: 4.1, 4.2, 4.3, ...
VERSION_INFO = (4, 17)
VERSION = ".".join(map(str, VERSION_INFO))
WINDOWS_VERSION = ".".join(map(str, (*VERSION_INFO, 0, 0)))
