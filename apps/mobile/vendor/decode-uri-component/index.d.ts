/** Decodes a URI component; malformed percent-encoding is decoded best-effort (super-linear on many distinct malformed runs; callers bound input length). */
declare function decodeUriComponent(encodedURI: string): string;
export = decodeUriComponent;
