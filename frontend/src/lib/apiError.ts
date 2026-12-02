// HTTP error of a backend call: the status lets callers tell 404 / 429 / others apart.
export class ApiError extends Error {
  public readonly status: number;

  public constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}
