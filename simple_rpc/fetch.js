async (req) => {
    const method = req.method || "GET";
    const bodyless = method.toUpperCase() === "GET" || method.toUpperCase() === "HEAD";
    const res = await fetch(req.url, {
        method,
        headers: req.headers || {},
        body: bodyless ? undefined : (req.body ?? undefined),
        credentials: "include",
    });
    const buffer = await res.arrayBuffer();
    let body;
    try {
        body = new TextDecoder(req.encoding || "utf-8").decode(buffer);
    } catch {
        body = new TextDecoder("utf-8").decode(buffer);
    }
    const headers = {};
    res.headers.forEach((v, k) => {
        headers[k] = v;
    });
    return {
        status: res.status,
        url: res.url,
        redirected: res.redirected,
        headers,
        body
    };
}
