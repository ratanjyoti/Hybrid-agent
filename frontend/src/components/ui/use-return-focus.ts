"use client"

import * as React from "react"

function focusIfPossible(el: HTMLElement | null): boolean {
  if (!el?.isConnected) return false
  el.focus()
  return document.activeElement === el
}

/**
 * Focus return for dialogs and sheets (plan 7.9: "Dialogs trap focus and return it on close").
 *
 * Radix gives focus back only to its own Trigger. The app opens its dialogs from state, without a Trigger, so on
 * close focus fell to <body> and the next Tab started again at the skip link. This remembers the element that had
 * focus when the dialog opened and focuses it again on close. When that element is gone (a deleted row, another
 * page), focus goes to the main area. A caller that handles focus itself calls preventDefault in its own
 * onCloseAutoFocus; focus that has already moved on (another dialog, a field the next page focused) is left alone.
 */
export function useReturnFocus(
  onOpenAutoFocus?: (event: Event) => void,
  onCloseAutoFocus?: (event: Event) => void
) {
  const opener = React.useRef<HTMLElement | null>(null)
  return {
    onOpenAutoFocus: (event: Event) => {
      // Radix fires this before it moves focus into the dialog, so the active element is still the opener.
      const active = document.activeElement
      opener.current =
        active instanceof HTMLElement && active !== document.body ? active : null
      onOpenAutoFocus?.(event)
    },
    onCloseAutoFocus: (event: Event) => {
      onCloseAutoFocus?.(event)
      const target = opener.current
      opener.current = null
      if (event.defaultPrevented) return
      const active = document.activeElement
      if (active && active !== document.body) {
        event.preventDefault()
        return
      }
      if (!target) return // opened by a Radix Trigger or by the mouse in Safari: Radix's own handling applies
      if (focusIfPossible(target) || focusIfPossible(document.getElementById("main"))) {
        event.preventDefault()
      }
    },
  }
}
