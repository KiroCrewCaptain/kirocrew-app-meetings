import { useEffect, useRef, type FocusEvent } from 'react'

/**
 * Moves keyboard focus on when a render removes the control that holds it.
 *
 * A control that a status change or a list update can remove spreads
 * `handoff(key)`. While it has focus it is held. Once a render has removed it
 * and focus fell to the page body, focus moves to `successor(key)`. Moving
 * focus elsewhere releases the hold, so focus the user moved is never taken.
 */
export function useFocusHandoff<K>(successor: (key: K) => HTMLElement | null | undefined) {
  const held = useRef<{ control: HTMLElement; key: K } | null>(null)
  useEffect(() => {
    const hold = held.current
    if (hold === null || hold.control.isConnected) return
    held.current = null
    if (document.activeElement === null || document.activeElement === document.body) {
      successor(hold.key)?.focus()
    }
  })
  return (key: K) => ({
    onFocus: (event: FocusEvent<HTMLElement>) => {
      held.current = { control: event.currentTarget, key }
    },
    // Read once the blur has settled. A control that a render is removing is
    // no longer connected then, and its removal is what hands focus on. A
    // window blur leaves the control focused, so the hold survives it.
    onBlur: (event: FocusEvent<HTMLElement>) => {
      const control = event.currentTarget
      queueMicrotask(() => {
        const moved = control.isConnected && document.activeElement !== control
        if (moved && held.current?.control === control) held.current = null
      })
    },
  })
}
