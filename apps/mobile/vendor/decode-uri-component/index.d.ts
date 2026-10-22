/** Decodes a URI component; malformed percent-encoding is decoded best-effort in linear time. */
declare function decodeUriComponent(encodedURI: string): string;
export = decodeUriComponent;
