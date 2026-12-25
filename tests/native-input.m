#import "../src/macos/workspace-input.h"
#include <assert.h>
static NSEvent* Scroll(BOOL precise,int phase,BOOL mos){
 CGEventSourceRef source=CGEventSourceCreate(kCGEventSourceStatePrivate);CGEventSourceSetUserData(source,mos?0x4D4F53534D4F4F54LL:0);
 CGEventRef cg=CGEventCreateScrollWheelEvent(source,precise?kCGScrollEventUnitPixel:kCGScrollEventUnitLine,2,precise?15:3,precise?-4:-2);
 CGEventSetIntegerValueField(cg,kCGScrollWheelEventScrollPhase,phase);NSEvent*event=[NSEvent eventWithCGEvent:cg];CFRelease(cg);CFRelease(source);return event;
}
@interface EchoDisplay:VZVirtualMachineView
@property NSUInteger calls;
@end
@implementation EchoDisplay
- (void)otherMouseDown:(NSEvent*)event {(void)event;self.calls++;}
- (void)otherMouseUp:(NSEvent*)event {(void)event;self.calls++;}
- (void)otherMouseDragged:(NSEvent*)event {(void)event;self.calls++;}
- (void)mouseMoved:(NSEvent*)event {self.calls++;[self.nextResponder mouseMoved:event];}
@end
int main(void){@autoreleasepool{
 [NSApplication sharedApplication];[NSApp setActivationPolicy:NSApplicationActivationPolicyProhibited];
 NSEvent*wheel=Scroll(NO,0,NO);NSPoint p=WorkspaceGuestScroll(wheel,4,YES);assert(p.x==320&&p.y==480);
 NSEvent*track=Scroll(YES,1,NO);assert(WorkspaceIsTrackpadEvent(track));p=WorkspaceGuestScroll(track,8,YES);assert(p.x==4&&p.y==15);p=WorkspaceGuestScroll(track,8,NO);assert(p.x==-4&&p.y==-15);
 NSEvent*oldMos=Scroll(YES,0,NO);assert(!WorkspaceIsTrackpadEvent(oldMos));p=WorkspaceGuestScroll(oldMos,4,YES);assert(p.x==16&&p.y==60);
 NSEvent*taggedMos=Scroll(YES,1,YES);assert(!WorkspaceIsTrackpadEvent(taggedMos));p=WorkspaceGuestScroll(taggedMos,4,YES);assert(p.y==60);
 WorkspaceMachineView *view=[[WorkspaceMachineView alloc]initWithFrame:NSMakeRect(0,0,1000,700)];assert(![view isKindOfClass:VZVirtualMachineView.class]);assert([view.displayView isKindOfClass:VZVirtualMachineView.class]);assert(view.acceptsFirstResponder);assert(view.inputContext!=nil);
 __block NSString*committed=nil;view.commitTextHandler=^(NSString*s,void(^done)(BOOL)){committed=s;if(done)done(YES);};[view setMarkedText:@"zhongwen" selectedRange:NSMakeRange(8,0) replacementRange:NSMakeRange(NSNotFound,0)];assert(view.hasMarkedText);[view insertText:@"中文🙂" replacementRange:NSMakeRange(NSNotFound,0)];assert([committed isEqual:@"中文🙂"]&&!view.hasMarkedText);assert(view.selectedRange.location==NSNotFound);
 __block int copies=0,pastes=0;view.copyHandler=^{copies++;};view.pasteHandler=^{pastes++;};
 for(NSNumber*n in @[@8,@9]){NSEvent*e=[NSEvent keyEventWithType:NSEventTypeKeyDown location:NSZeroPoint modifierFlags:NSEventModifierFlagCommand timestamp:0 windowNumber:0 context:nil characters:n.intValue==8?@"c":@"v" charactersIgnoringModifiers:n.intValue==8?@"c":@"v" isARepeat:NO keyCode:n.intValue];assert([view performKeyEquivalent:e]);}assert(copies==1&&pastes==1);
 EchoDisplay *echo=[[EchoDisplay alloc]initWithFrame:view.bounds];[view.displayView removeFromSuperview];view.displayView=echo;[view addSubview:echo];
 NSEvent*move=[NSEvent mouseEventWithType:NSEventTypeMouseMoved location:NSMakePoint(10,10) modifierFlags:0 timestamp:0 windowNumber:0 context:nil eventNumber:1 clickCount:0 pressure:0];[view mouseMoved:move];assert(echo.calls==1&&!view.forwardingPointer);
 [view cursorUpdate:move];[view mouseEntered:move];[view mouseExited:move];assert(echo.calls==1);
 for(CGMouseButton button=2;button<=3;button++){
  for(NSNumber *type in @[@(kCGEventOtherMouseDown),@(kCGEventOtherMouseDragged),@(kCGEventOtherMouseUp)]){
   CGEventRef cg=CGEventCreateMouseEvent(NULL,type.unsignedIntValue,CGPointMake(10,10),button);
   NSEvent *event=[NSEvent eventWithCGEvent:cg];CFRelease(cg);
   assert(event.buttonNumber==button);
   if(event.type==NSEventTypeOtherMouseDown)[view otherMouseDown:event];
   else if(event.type==NSEventTypeOtherMouseUp)[view otherMouseUp:event];
   else [view otherMouseDragged:event];
  }
  assert(echo.calls==(button==2?1:4));
 }
 puts("PASS: middle-click filter, native gesture direction, legacy/Mos mouse scaling, separate input responder, Chinese composition and native Command clipboard actions");
}return 0;}
