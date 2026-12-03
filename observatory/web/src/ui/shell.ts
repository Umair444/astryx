/* THE one answer to "is this the phone shell" (goal 12823; abstractor-1 69182 found six hand copies of it). Below md the
   shell is a phone's: the bottom tab bar and a burger; from md (992px) it has the sidebar. A tablet held upright is a
   phone here. Every layout that branches on the shell reads these, never a width of its own. */
export const SHELL_PX = 992
export const PHONE_SHELL = `(max-width: ${SHELL_PX - 0.02}px)`
export const DESK_SHELL = `(min-width: ${SHELL_PX}px)`
