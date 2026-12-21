/** Clears the local session first, so a failed revoke does not keep the user signed in. */
export async function endSession(
  refreshToken: string | null,
  clearLocal: () => void,
  revoke: (refreshToken: string) => Promise<unknown>,
): Promise<void> {
  clearLocal();
  if (!refreshToken) return;
  try {
    await revoke(refreshToken);
  } catch {
    // An unrevoked token still expires on its own.
  }
}
