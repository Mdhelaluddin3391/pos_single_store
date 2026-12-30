let inMemoryToken = null;

export const setCachedToken = (token) => {
  inMemoryToken = token;
};

export const getCachedToken = () => inMemoryToken;

export const clearCachedToken = () => {
  inMemoryToken = null;
};
