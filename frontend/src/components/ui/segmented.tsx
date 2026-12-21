"use client"

import * as React from "react"
import { cn } from "cn"
import { RadioGroup as RadioGroupPrimitive } from "radix-ui"

/**
 * Segmented control: one choice out of a few, shown as joined pills. It is an ARIA radio group (Radix RadioGroup),
 * so it is one Tab stop and the arrow keys move the choice, as screen-reader users expect.
 */
function Segmented({
  className,
  ...props
}: React.ComponentProps<typeof RadioGroupPrimitive.Root>) {
  return (
    <RadioGroupPrimitive.Root
      data-slot="segmented"
      className={cn(
        "inline-flex flex-wrap rounded-lg border bg-background p-0.5",
        className
      )}
      {...props}
    />
  )
}

function SegmentedItem({
  className,
  ...props
}: React.ComponentProps<typeof RadioGroupPrimitive.Item>) {
  return (
    <RadioGroupPrimitive.Item
      data-slot="segmented-item"
      className={cn(
        "h-8 rounded-md px-3 text-small text-text-muted transition-colors hover:text-text disabled:pointer-events-none disabled:opacity-50 data-checked:bg-surface-3 data-checked:font-medium data-checked:text-text max-[899px]:h-10",
        className
      )}
      {...props}
    />
  )
}

export { Segmented, SegmentedItem }
