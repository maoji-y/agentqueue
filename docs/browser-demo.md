# Demo in the browser

This page runs the real agentqueue package in your browser with Pyodide. Five jobs each run three steps. Crash the worker at a point you choose, let the lease run out and watch the next worker skip the steps that were already saved.

<iframe src="../demo/index.html" title="agentqueue demo" style="width:100%;height:1250px;border:1px solid #8884;border-radius:8px"></iframe>

[Open the demo in its own page](demo/index.html).

The model is a stand-in function and "crash" raises an exception at the same crash points the kill test uses, because a browser tab has no sockets and cannot SIGKILL itself. The queue, leases, replay, outbox and receiver are the real code. The real-model chaos runs are on the [results page](results.md).
