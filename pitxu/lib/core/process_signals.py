import signal


def ignore_sigterm():
    """
    Initializer of the Manager process: it must outlive the SIGTERM that systemd sends to every process
    of the service, as Main still needs the queues while it closes everything. Main shuts it down at the end.

    It lives in its own module, importing nothing else: the Manager process unpickles it by its module path,
    and importing it from a bigger module would load that one (and its imports) into the Manager.
    """
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
