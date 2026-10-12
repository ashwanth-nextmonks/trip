import { api, ApiError, OfflineError } from '../api/client';

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;

const reply = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body });

beforeEach(() => mockFetch.mockReset());

describe('api client', () => {
  it('sends dev identity on reads and an idempotency key on writes', async () => {
    mockFetch.mockResolvedValueOnce(reply([]));
    await api.get('/v1/trips');
    const getHeaders = mockFetch.mock.calls[0][1].headers;
    expect(getHeaders['X-Dev-User']).toBeTruthy();
    expect(getHeaders['Idempotency-Key']).toBeUndefined();

    mockFetch.mockResolvedValueOnce(reply({}, 201));
    await api.post('/v1/trips/t/travelers', { label: 'A' });
    expect(mockFetch.mock.calls[1][1].headers['Idempotency-Key']).toMatch(/^uuid-/);
  });

  it('maps server error details', async () => {
    mockFetch.mockResolvedValueOnce(reply({ detail: { code: 'VALIDATION_BLOCKED', message: 'Blocked' } }, 409));
    await expect(api.post('/x', {})).rejects.toMatchObject({ status: 409, code: 'VALIDATION_BLOCKED', message: 'Blocked' });
  });

  it('reports network failures as offline, never as data', async () => {
    mockFetch.mockRejectedValueOnce(new TypeError('Network request failed'));
    await expect(api.get('/v1/trips')).rejects.toBeInstanceOf(OfflineError);
  });

  it('keeps server errors distinct from offline', async () => {
    mockFetch.mockResolvedValueOnce(reply(null, 500));
    await expect(api.get('/x')).rejects.toBeInstanceOf(ApiError);
  });
});
