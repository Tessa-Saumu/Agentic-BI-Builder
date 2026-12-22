// HTTP calls; every failure becomes an Error carrying the server's message.
async function request(url, options) {
  const response = await fetch(url, options);
  const body = await response.json().catch(() => null);
  if (!response.ok) throw new Error(body?.error?.message ?? "The request failed.");
  return body;
}

export const get = (url) => request(url);

export const post = (url, data = {}) => request(url, {
  method: "POST",
  headers: { "content-type": "application/json" },
  body: JSON.stringify(data),
});

export const upload = (files) => {
  const form = new FormData();
  for (const file of files) form.append("file", file);
  return request("/api/sessions", { method: "POST", body: form });
};

export async function finished(job) {
  while (job.status === "pending" || job.status === "running") {
    await new Promise((resolve) => setTimeout(resolve, 300));
    job = await get(`/api/sessions/${job.session_id}/jobs/${job.request_id}`);
  }
  return job;
}
