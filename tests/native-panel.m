// Exercise the compatibility build without a VM, control socket, pasteboard or visible window.
#define WORKSPACE_FILE_RECEIVER 1
#define main WorkspaceApplicationMain
#import "../src/macos/main.m"
#undef main
#include <assert.h>

int main(void) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyProhibited];
        WorkspacePanel *controls=[WorkspacePanel new];
        [controls preparePanel];
        NSPanel *panel=controls.panel;
        [controls preparePanel];
        assert(panel && panel==controls.panel && !panel.visible);
        assert([controls.mode isEqual:@"off"] && !controls.session && !controls.report.editable);
        NSMutableSet *actions=[NSMutableSet set];
        for(NSView *view in panel.contentView.subviews){
            if(![view isKindOfClass:NSButton.class])continue;
            NSButton *button=(NSButton *)view;
            assert(button.target==controls && button.action==@selector(choose:));
            assert(NSContainsRect(panel.contentView.bounds,button.frame));
            [actions addObject:button.identifier];
        }
        assert(actions.count==21 && [actions containsObject:@"health"] &&
               [actions containsObject:@"emergency"] && [actions containsObject:@"restore"]);
        puts("Verified 21 controls in hidden panel");
    }
}
