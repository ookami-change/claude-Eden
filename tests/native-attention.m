// Exercise the actual native gate without activating a window or bouncing a real icon.
#import <Cocoa/Cocoa.h>
#import "../src/macos/workspace-attention.h"
#include <assert.h>

int main(void) {
    @autoreleasepool {
        assert(!WorkspaceCompletionBytes([NSData data]));
        assert(!WorkspaceCompletionBytes([NSData dataWithBytes:"D\0" length:2]));
        assert(!WorkspaceCompletionBytes([NSData dataWithBytes:"message" length:7]));
        assert(WorkspaceCompletionBytes([NSData dataWithBytes:"D" length:1]));
        assert(WorkspaceCompletionBytes([NSData dataWithBytes:"DD" length:2]));
        WorkspaceAttention *gate=[WorkspaceAttention new];
        __block int bounces=0, clears=0;
        gate.show=^(BOOL pending){if(pending)bounces++;else clears++;};
        [gate completedAt:1 inBackground:YES available:YES];
        gate.enabled=YES;
        [gate completedAt:2 inBackground:NO available:YES];
        [gate completedAt:3 inBackground:YES available:NO];
        assert(!gate.pending && !bounces);
        [gate completedAt:4 inBackground:YES available:YES];
        [gate completedAt:8.99 inBackground:YES available:YES];
        assert(gate.pending && bounces==1);
        [gate completedAt:9 inBackground:YES available:YES];
        assert(gate.pending && bounces==2);
        [gate clear];[gate clear];
        assert(!gate.pending && clears==1);
        [gate completedAt:10 inBackground:YES available:YES];
        assert(bounces==3 && gate.pending);
        puts("Verified fixed completion bytes, mute, foreground, lock, coalescing and badge reset");
    }
}
