"""Select the three-byte UTF-8 handshake only for pre-utf8mb4 servers."""

import re

from pymysql.charset import charset_by_id
from pymysql.connections import Connection


def _needs_legacy_utf8(server_version):
    # MariaDB 10.x often prefixes the actual version with a MySQL compatibility version.
    if server_version.startswith("5.5.5-") and "mariadb" in server_version.lower():
        server_version = server_version[len("5.5.5-"):]
    match = re.match(r"(\d+)\.(\d+)\.(\d+)", server_version)
    return bool(match and tuple(map(int, match.groups())) < (5, 5, 3))


class LegacyAwareConnection(Connection):
    def _request_authentication(self):
        requests_utf8 = self.charset.lower() in ("utf8", "utf8mb3", "utf8mb4")
        if not requests_utf8 or not _needs_legacy_utf8(self.server_version):
            return super()._request_authentication()

        # PyMySQL maps its "utf8" alias to utf8mb4. Select collation 33 by
        # its driver name for the handshake, then use the server's historical
        # spelling for SET NAMES during the driver's normal session setup.
        self.charset = charset_by_id(33).name
        try:
            return super()._request_authentication()
        finally:
            self.charset = "utf8"
