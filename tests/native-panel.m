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
        NSSet *expected=[NSSet setWithArray:@[@"ssh on",@"ssh off",@"clipboard both",@"clipboard off",
             @"autostart ssh",@"autostart clipboard",@"sharing",@"restore"]];
        assert([actions isEqual:expected]);
        assert(controls.startupButtons.count==2 && !controls.startupButtons[@"ssh"].enabled);
        assert(controls.unlock.hidden);
        puts("Verified two sharing rows, startup choices, status refresh and legacy unlock");
    }
}
