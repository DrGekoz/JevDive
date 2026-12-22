export const REPO = 'https://github.com/DrGekoz/JevDive'
export const RELEASE = `${REPO}/releases/latest`
export const INSTALLER = `${RELEASE}/download/JevDiveSetup.exe` // the newest release's installer
export const BASE = import.meta.env.BASE_URL

export const asset = (path: string) => `${BASE}${path}`
