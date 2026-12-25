#import <Cocoa/Cocoa.h>
#import <Virtualization/Virtualization.h>
#include <math.h>

static BOOL WorkspaceIsMosEvent(NSEvent *event) {
    CGEventRef cg=event.CGEvent;if(!cg)return NO;
    if(CGEventGetIntegerValueField(cg,kCGEventSourceUserData)==0x4D4F53534D4F4F54LL)return YES;
    pid_t source=(pid_t)CGEventGetIntegerValueField(cg,kCGEventSourceUnixProcessID);
    return source>0&&[[NSRunningApplication runningApplicationWithProcessIdentifier:source].bundleIdentifier isEqual:@"com.caldis.Mos"];
}

// Mos marks synthesized mouse scrolling. Its precise events remain mouse input.
static BOOL WorkspaceIsTrackpadEvent(NSEvent *event) {
    if(event.type!=NSEventTypeScrollWheel || !event.hasPreciseScrollingDeltas || WorkspaceIsMosEvent(event))return NO;
    // Precision alone also describes the old Mos release installed here.
    // Actual touch gestures carry a phase, momentum or gesture scroll count.
    return event.phase!=NSEventPhaseNone || event.momentumPhase!=NSEventPhaseNone ||
        CGEventGetIntegerValueField(event.CGEvent,kCGScrollWheelEventScrollCount)!=0;
}

static NSPoint WorkspaceGuestScroll(NSEvent *event,double multiplier,BOOL correctTrackpad) {
    if(event.type!=NSEventTypeScrollWheel)return NSZeroPoint;
    BOOL trackpad=WorkspaceIsTrackpadEvent(event);
    double factor=trackpad?(correctTrackpad?1.0:-1.0):
        isfinite(multiplier)&&multiplier>=1&&multiplier<=8?multiplier:1.0;
    if(!event.hasPreciseScrollingDeltas)factor*=40;
    double x=-event.scrollingDeltaX*factor,y=event.scrollingDeltaY*factor;
    // Linux positive vertical wheel moves up; horizontal wheel moves right.
    return NSMakePoint(isfinite(x)?x:0,isfinite(y)?y:0);
}

static int WorkspaceClipboardShortcut(NSEvent *event) {
    if(event.type!=NSEventTypeKeyDown || !(event.modifierFlags&NSEventModifierFlagCommand) ||
       (event.modifierFlags&(NSEventModifierFlagControl|NSEventModifierFlagOption|NSEventModifierFlagShift)))return 0;
    if(event.keyCode==8)return 1;
    if(event.keyCode==9)return 2;
    return 0;
}

static NSString *WorkspaceControlShortcutKey(NSEvent *event) {
    if(event.type!=NSEventTypeKeyDown || !(event.modifierFlags&NSEventModifierFlagCommand) ||
       (event.modifierFlags&(NSEventModifierFlagControl|NSEventModifierFlagOption)))return nil;
    NSString *key=event.charactersIgnoringModifiers.lowercaseString;
    if([key isEqual:@"+"])key=@"=";
    else if([key isEqual:@"_"])key=@"-";
    else if([key isEqual:@"{"])key=@"[";
    else if([key isEqual:@"}"])key=@"]";
    if(key.length!=1 || [@"qhm" containsString:key])return nil;
    return [@"abcdefghijklmnopqrstuvwxyz0123456789=-[]" containsString:key]?key:nil;
}

@interface WorkspaceMachineView:NSView<NSTextInputClient>
@property(strong) VZVirtualMachineView *displayView;
@property BOOL forwardingPointer;
@property BOOL forwardingKeyboard;
@property(strong) NSTrackingArea *motionTracking;
@property(strong) VZVirtualMachine *virtualMachine;
@property BOOL capturesSystemKeys;
@property double wheelMultiplier;
@property BOOL correctTrackpadDirection;
@property(copy) void (^commitTextHandler)(NSString *text, void (^done)(BOOL committed));
@property(copy) void (^caretMoveHandler)(NSInteger move, void (^done)(void));
@property BOOL textCommitInFlight;
@property NSInteger pendingCaretMove;
@property(copy) void (^copyHandler)(void);
@property(copy) void (^pasteHandler)(void);
@property(copy) void (^controlShortcutHandler)(NSString*,BOOL);
@property(strong) NSMutableAttributedString *composition;
@property NSRange compositionSelection;
@property(strong) NSTextField *compositionLabel;
@property NSPoint textAnchor;
@property(strong) NSEvent *interpretingEvent;
@property BOOL forwardedInterpretingEvent;
@property(strong) NSMutableIndexSet *consumedKeys;
@property(strong) NSTextInputContext *compositionContext;
@end
@implementation WorkspaceMachineView
- (void)updateTrackingAreas {
    if(self.motionTracking)[self removeTrackingArea:self.motionTracking];
    self.motionTracking=[[NSTrackingArea alloc]initWithRect:NSZeroRect options:NSTrackingMouseMoved|NSTrackingMouseEnteredAndExited|NSTrackingActiveAlways|NSTrackingInVisibleRect owner:self userInfo:nil];
    [self addTrackingArea:self.motionTracking];[super updateTrackingAreas];
}
- (BOOL)acceptsFirstResponder {return YES;}
- (BOOL)acceptsFirstMouse:(NSEvent*)event {return YES;}
- (NSView*)hitTest:(NSPoint)point {return NSPointInRect(point,self.frame)?self:nil;}
- (VZVirtualMachine*)virtualMachine {return self.displayView.virtualMachine;}
- (void)setVirtualMachine:(VZVirtualMachine*)vm {self.displayView.virtualMachine=vm;}
- (BOOL)capturesSystemKeys {return self.displayView.capturesSystemKeys;}
- (void)setCapturesSystemKeys:(BOOL)value {self.displayView.capturesSystemKeys=value;}
- (void)copy:(id)sender {if(self.copyHandler)self.copyHandler();}
- (void)paste:(id)sender {if(self.pasteHandler)self.pasteHandler();}
- (void)cut:(id)sender {if(self.controlShortcutHandler)self.controlShortcutHandler(@"x",NO);}
- (void)selectAll:(id)sender {if(self.controlShortcutHandler)self.controlShortcutHandler(@"a",NO);}
- (void)undo:(id)sender {if(self.controlShortcutHandler)self.controlShortcutHandler(@"z",NO);}
- (void)redo:(id)sender {if(self.controlShortcutHandler)self.controlShortcutHandler(@"z",YES);}
- (BOOL)performKeyEquivalent:(NSEvent*)event {
    int shortcut=WorkspaceClipboardShortcut(event);
    if(shortcut==1){[self copy:nil];return YES;}
    if(shortcut==2){[self paste:nil];return YES;}
    NSString *key=WorkspaceControlShortcutKey(event);
    if(key&&self.controlShortcutHandler){self.controlShortcutHandler(key,(event.modifierFlags&NSEventModifierFlagShift)!=0);return YES;}
    return [super performKeyEquivalent:event];
}
- (BOOL)validateMenuItem:(NSMenuItem*)item {
    if(item.action==@selector(copy:)||item.action==@selector(paste:)||item.action==@selector(cut:)||item.action==@selector(selectAll:)||item.action==@selector(undo:)||item.action==@selector(redo:))
        return self.virtualMachine.state==VZVirtualMachineStateRunning;
    return YES;
}
- (instancetype)initWithFrame:(NSRect)frame {
    if((self=[super initWithFrame:frame])){
        _displayView=[[VZVirtualMachineView alloc]initWithFrame:self.bounds];
        _displayView.autoresizingMask=NSViewWidthSizable|NSViewHeightSizable;
        [self addSubview:_displayView];
        _composition=[NSMutableAttributedString new];_consumedKeys=[NSMutableIndexSet new];
        _textAnchor=NSMakePoint(24,48);_correctTrackpadDirection=YES;
        _compositionLabel=[NSTextField labelWithString:@""];
        _compositionLabel.font=[NSFont systemFontOfSize:18];_compositionLabel.drawsBackground=YES;
        _compositionLabel.backgroundColor=NSColor.textBackgroundColor;
        _compositionLabel.textColor=NSColor.textColor;_compositionLabel.hidden=YES;
        _compositionLabel.selectable=NO;[self addSubview:_compositionLabel];
    }return self;
}
- (void)forwardPointerEvent:(NSEvent*)e {
    if(self.forwardingPointer)return;self.forwardingPointer=YES;
    @try {switch(e.type){
        case NSEventTypeLeftMouseDown:[self.displayView mouseDown:e];break;
        case NSEventTypeLeftMouseUp:[self.displayView mouseUp:e];break;
        case NSEventTypeLeftMouseDragged:[self.displayView mouseDragged:e];break;
        case NSEventTypeMouseMoved:[self.displayView mouseMoved:e];break;
        case NSEventTypeRightMouseDown:[self.displayView rightMouseDown:e];break;
        case NSEventTypeRightMouseUp:[self.displayView rightMouseUp:e];break;
        case NSEventTypeRightMouseDragged:[self.displayView rightMouseDragged:e];break;
        case NSEventTypeOtherMouseDown:[self.displayView otherMouseDown:e];break;
        case NSEventTypeOtherMouseUp:[self.displayView otherMouseUp:e];break;
        case NSEventTypeOtherMouseDragged:[self.displayView otherMouseDragged:e];break;
        case NSEventTypeScrollWheel:[self.displayView scrollWheel:e];break;
        default:break;
    }} @finally {self.forwardingPointer=NO;}
}
- (void)forwardKeyboardEvent:(NSEvent*)e {
    if(self.forwardingKeyboard)return;self.forwardingKeyboard=YES;
    @try {switch(e.type){
        case NSEventTypeKeyDown:[self.displayView keyDown:e];break;
        case NSEventTypeKeyUp:[self.displayView keyUp:e];break;
        case NSEventTypeFlagsChanged:[self.displayView flagsChanged:e];break;
        default:break;
    }} @finally {self.forwardingKeyboard=NO;}
}
- (void)scrollWheel:(NSEvent*)event {[self forwardPointerEvent:event];}
- (NSTextInputContext*)inputContext {
    if(!self.compositionContext)self.compositionContext=[[NSTextInputContext alloc]initWithClient:self];
    return self.compositionContext;
}
- (void)mouseDown:(NSEvent*)event {
    [self.inputContext discardMarkedText];[self unmarkText];
    self.textAnchor=[self convertPoint:event.locationInWindow fromView:nil];
    [self forwardPointerEvent:event];[self.window makeFirstResponder:self];
}
- (void)mouseUp:(NSEvent*)e {[self forwardPointerEvent:e];}
- (void)mouseDragged:(NSEvent*)e {[self forwardPointerEvent:e];}
- (void)mouseMoved:(NSEvent*)e {[self forwardPointerEvent:e];}
- (void)rightMouseDown:(NSEvent*)e {[self forwardPointerEvent:e];[self.window makeFirstResponder:self];}
- (void)rightMouseUp:(NSEvent*)e {[self forwardPointerEvent:e];}
- (void)rightMouseDragged:(NSEvent*)e {[self forwardPointerEvent:e];}
- (void)otherMouseDown:(NSEvent*)e {
    // X11 pastes the primary selection on middle click. A wheel click would
    // drop the last selected text into the focused Claude input.
    if(e.buttonNumber==2)return;
    [self forwardPointerEvent:e];[self.window makeFirstResponder:self];
}
- (void)otherMouseUp:(NSEvent*)e {if(e.buttonNumber==2)return;[self forwardPointerEvent:e];}
- (void)otherMouseDragged:(NSEvent*)e {if(e.buttonNumber==2)return;[self forwardPointerEvent:e];}
// The display is a child: forwarding an inherited cursor/enter/exit method to
// it sends the event back up to this parent, so terminate those here.
- (void)mouseEntered:(NSEvent*)e {}
- (void)mouseExited:(NSEvent*)e {}
- (void)cursorUpdate:(NSEvent*)e {[NSCursor.arrowCursor set];}
- (void)flagsChanged:(NSEvent*)event {
    // Host Edit shortcuts must not leave Super held in the guest.
    if(event.keyCode==54 || event.keyCode==55)return;
    [self forwardKeyboardEvent:event];
}
- (void)forwardInterpretingEvent {
    if(self.interpretingEvent&&!self.forwardedInterpretingEvent){
        self.forwardedInterpretingEvent=YES;[self forwardKeyboardEvent:self.interpretingEvent];
    }
}
- (void)keyDown:(NSEvent*)event {
    if(WorkspaceClipboardShortcut(event)||WorkspaceControlShortcutKey(event)){[self performKeyEquivalent:event];return;}
    if(event.modifierFlags&(NSEventModifierFlagCommand|NSEventModifierFlagControl)){
        [self forwardKeyboardEvent:event];return;
    }
    self.interpretingEvent=event;self.forwardedInterpretingEvent=NO;
    if(![self.inputContext handleEvent:event])[self forwardInterpretingEvent];
    if(!self.forwardedInterpretingEvent)[self.consumedKeys addIndex:event.keyCode];
    self.interpretingEvent=nil;
}
- (void)keyUp:(NSEvent*)event {
    if([self.consumedKeys containsIndex:event.keyCode]){[self.consumedKeys removeIndex:event.keyCode];return;}
    [self forwardKeyboardEvent:event];
}
- (void)applyPendingCaretMove {
    NSInteger move=self.pendingCaretMove;self.pendingCaretMove=0;if(!move)return;
    if(self.caretMoveHandler){self.caretMoveHandler(move,^{});return;}
    unsigned short keyCode=move<0?123:124;NSInteger times=move<0?-move:move;
    for(NSInteger i=0;i<times;i++){
        NSEvent *down=[NSEvent keyEventWithType:NSEventTypeKeyDown location:NSZeroPoint modifierFlags:0 timestamp:NSProcessInfo.processInfo.systemUptime windowNumber:self.window.windowNumber context:nil characters:@"\uF702" charactersIgnoringModifiers:@"\uF702" isARepeat:NO keyCode:keyCode];
        NSEvent *up=[NSEvent keyEventWithType:NSEventTypeKeyUp location:NSZeroPoint modifierFlags:0 timestamp:NSProcessInfo.processInfo.systemUptime windowNumber:self.window.windowNumber context:nil characters:@"\uF702" charactersIgnoringModifiers:@"\uF702" isARepeat:NO keyCode:keyCode];
        [self forwardKeyboardEvent:down];[self forwardKeyboardEvent:up];
    }
}
- (void)insertText:(id)value replacementRange:(NSRange)range {
    NSString *text=[value isKindOfClass:NSAttributedString.class]?[value string]:value;
    if(![text isKindOfClass:NSString.class]||!text.length)return;
    BOOL composing=self.hasMarkedText;[self unmarkText];
    // Plain ABC typing remains on the original low-latency hardware path.
    if(!composing&&self.interpretingEvent&&[text isEqual:self.interpretingEvent.characters]&&
       [text canBeConvertedToEncoding:NSASCIIStringEncoding]){[self forwardInterpretingEvent];return;}
    if(!self.commitTextHandler)return;
    self.textCommitInFlight=YES;
    __weak WorkspaceMachineView *weakSelf=self;
    self.commitTextHandler(text,^(BOOL committed){
        WorkspaceMachineView *view=weakSelf;if(!view)return;
        view.textCommitInFlight=NO;
        if(committed)[view applyPendingCaretMove];
        else view.pendingCaretMove=0;
    });
}
- (void)doCommandBySelector:(SEL)selector {
    // Punctuation keys are sometimes delivered as deleteBackward when the
    // client reports a document caret. Only a real delete key may reach the guest.
    if(selector==@selector(deleteBackward:)||selector==@selector(deleteForward:)){
        unsigned short code=self.interpretingEvent.keyCode;
        if(code!=51&&code!=117)return;
    }
    // Sogou moves the caret after inserting a quote pair. That arrow arrives
    // before the asynchronous text commit, so it would land in front of the
    // previous character. Hold it until the text is in the guest.
    if(selector==@selector(moveLeft:)||selector==@selector(moveRight:)){
        if(self.textCommitInFlight){self.pendingCaretMove+=selector==@selector(moveLeft:)?-1:1;return;}
    }
    [self forwardInterpretingEvent];
}
- (BOOL)hasMarkedText {return self.composition.length>0;}
- (NSRange)markedRange {return self.hasMarkedText?NSMakeRange(0,self.composition.length):NSMakeRange(NSNotFound,0);}
- (NSRange)selectedRange {
    // {0,0} is a real caret. Input methods then replace the previous
    // character when committing brackets and quotes.
    return self.hasMarkedText?self.compositionSelection:NSMakeRange(NSNotFound,0);
}
- (void)setMarkedText:(id)value selectedRange:(NSRange)selected replacementRange:(NSRange)replacement {
    NSAttributedString *text=[value isKindOfClass:NSAttributedString.class]?value:[[NSAttributedString alloc]initWithString:value?:@""];
    [self.composition setAttributedString:text];
    self.compositionSelection=NSMakeRange(MIN(selected.location,text.length),MIN(selected.length,text.length-MIN(selected.location,text.length)));
    self.compositionLabel.attributedStringValue=text;[self.compositionLabel sizeToFit];
    NSSize size=self.compositionLabel.frame.size;size.width=MIN(MAX(size.width+16,60),self.bounds.size.width-16);size.height=MAX(size.height+8,30);
    self.compositionLabel.frame=NSMakeRect(fmax(8,fmin(self.textAnchor.x,self.bounds.size.width-size.width-8)),fmax(8,fmin(self.textAnchor.y-34,self.bounds.size.height-size.height-8)),size.width,size.height);
    self.compositionLabel.hidden=!text.length;
}
- (void)unmarkText {[self.composition setAttributedString:[[NSAttributedString alloc]initWithString:@""]];self.compositionSelection=NSMakeRange(0,0);self.compositionLabel.hidden=YES;}
- (NSArray<NSAttributedStringKey>*)validAttributesForMarkedText {return @[NSUnderlineStyleAttributeName,NSForegroundColorAttributeName,NSBackgroundColorAttributeName];}
- (NSAttributedString*)attributedSubstringForProposedRange:(NSRange)range actualRange:(NSRangePointer)actual {
    if(!self.hasMarkedText||range.location==NSNotFound||range.location>self.composition.length){if(actual)*actual=NSMakeRange(NSNotFound,0);return nil;}
    NSRange limited=NSMakeRange(range.location,MIN(range.length,self.composition.length-range.location));if(actual)*actual=limited;
    return [self.composition attributedSubstringFromRange:limited];
}
- (NSUInteger)characterIndexForPoint:(NSPoint)point {return NSNotFound;}
- (NSRect)firstRectForCharacterRange:(NSRange)range actualRange:(NSRangePointer)actual {
    if(actual)*actual=self.markedRange;
    NSRect rect=self.compositionLabel.hidden?NSMakeRect(self.textAnchor.x,self.textAnchor.y-28,1,24):self.compositionLabel.frame;
    return [self.window convertRectToScreen:[self convertRect:rect toView:nil]];
}
@end
