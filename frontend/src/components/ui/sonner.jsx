import { Toaster as Sonner } from "sonner"

const Toaster = ({
  ...props
}) => {
  return (
    // Sonner sends the focus back to where it was when it leaves the toasts, so
    // while one is shown, Tab goes round in circles and never reaches the rest
    // of the page. It cannot do that when it does not see the focus arrive.
    <div onFocusCapture={(event) => event.stopPropagation()}>
      <Sonner
        theme="light"
        className="toaster group"
        toastOptions={{
          classNames: {
            toast:
              "group toast group-[.toaster]:bg-background group-[.toaster]:text-foreground group-[.toaster]:border group-[.toaster]:shadow-lg",
            description: "group-[.toast]:text-muted-foreground",
            actionButton:
              "group-[.toast]:bg-primary group-[.toast]:text-primary-foreground",
            cancelButton:
              "group-[.toast]:bg-muted group-[.toast]:text-muted-foreground",
          },
        }}
        {...props} />
    </div>
  );
}

export { Toaster }
