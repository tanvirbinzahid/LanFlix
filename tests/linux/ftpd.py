from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.servers import FTPServer

a = DummyAuthorizer()
a.add_user("lanuser", "s3cr,et:pw", "/srv/media", perm="elr")
a.add_anonymous("/srv/media")
FTPHandler.authorizer = a
FTPHandler.passive_ports = range(60000, 60100)
FTPServer(("127.0.0.1", 2121), FTPHandler).serve_forever()
