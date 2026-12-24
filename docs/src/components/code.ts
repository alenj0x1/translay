// Plain text with `code` in backticks → HTML (the descriptions of the generated tables)
export const code = (s: string) =>
  s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/`([^`]+)`/g, "<code>$1</code>");
